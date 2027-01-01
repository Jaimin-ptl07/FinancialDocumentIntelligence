"""MilvusVectorStore -- VectorStore backed by a real Milvus instance via
pymilvus's MilvusClient.

Lives in retrieval's `infrastructure/` (does I/O): the `VectorStore` protocol
and `FakeVectorStore` live in `fdi.modules.retrieval.ports.vector`, and this
adapter satisfies that protocol structurally (rule 2: `infrastructure` sits
beside `ports`, below the services).

`MilvusClient` is imported at module level (rather than inside `__init__`) so
tests can monkeypatch `fdi.modules.retrieval.infrastructure.milvus.MilvusClient` with a fake --
no live Milvus call in the suite.

pymilvus ships NO py.typed marker (design spec sec 2.3) -- every value that
crosses this module's boundary is rebuilt into an explicitly-typed dict by
hand, never returned raw, so mypy --strict's warn_return_any has nothing to
catch here; no blanket ignore is needed."""

import contextlib
import functools
import re
import threading
import time
from collections.abc import Callable, Collection, Mapping
from typing import Concatenate, Final, cast

import structlog
from pymilvus import DataType, Function, FunctionType, MilvusClient

from fdi.core.config import Settings
from fdi.modules.retrieval.ports.vector import VectorStoreUnreachable
from fdi.observability import tracing

log = structlog.get_logger(__name__)

# Explicit, because Milvus REFUSES to output a SPARSE_FLOAT_VECTOR field --
# `output_fields=["*"]` fails the moment `sparse` exists on the schema.
_OUTPUT_FIELDS = [
    "text", "doc_id", "chunk_id", "section_type", "heading", "page", "basis", "kind",
]

# Schema v3 (S4, ADR-0005): `basis` and `kind` are filterable scalars, so a
# basis- or kind-scoped search is filtered INSIDE Milvus instead of
# over-fetching and filtering in memory. A collection created before v3 lacks
# them, and Milvus cannot add a field to a live collection -- hence a new
# collection name (`fdi_chunks_v3`) and a reindex, never an alter.
_DOC_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")

_REQUIRED_FIELDS = frozenset({"basis", "kind"})


def _entries_of(doc_id: str) -> str:
    """The filter for a Report's entries. The id becomes part of an expression: anything
    that is not a plain document id is refused rather than escaped."""
    if not _DOC_ID_RE.fullmatch(doc_id):
        raise ValueError(f"not a document id: {doc_id!r}")
    return f'doc_id == "{doc_id}"'


class CollectionSchemaError(RuntimeError):
    """The configured collection predates the schema this code writes."""

# The largest real chunk measured on the STTL FY2023-24 corpus is 10,253
# chars (section chunks have no size cap; only whole-table chunks are capped,
# at 4000). 65535 is Milvus's VARCHAR ceiling and costs nothing -- max_length
# is a validation bound, not an allocation.
_TEXT_MAX_LENGTH = 65535

# Every read is bounded: without a timeout pymilvus waits for ever on a server
# that accepts and does not answer. It is also pymilvus's retry budget -- a
# refused or dropped call is retried until it is spent. Writes (ingestion) are
# not bounded here: a flush may legitimately take long.
READ_TIMEOUT_S = 15.0

# A connect to a server that is down blocks for all of CONNECT_TIMEOUT_S, so
# after one fails, calls fail at once for RECONNECT_SECONDS before the next try.
CONNECT_TIMEOUT_S = 5.0
RECONNECT_SECONDS = 15.0

# Entries named in one delete: it is sent as an expression, which Milvus has to parse.
DELETE_BATCH: Final = 1000


def _reconnecting[**P, R](
    call: Callable[Concatenate["MilvusVectorStore", P], R],
) -> Callable[Concatenate["MilvusVectorStore", P], R]:
    """A store call that names an outage as one, and leaves no dead client behind."""

    @functools.wraps(call)
    def wrapper(self: "MilvusVectorStore", /, *args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return call(self, *args, **kwargs)
        except CollectionSchemaError:  # ours: Milvus did answer
            raise
        except Exception as exc:
            if self._drop_dead_client():
                log.warning("vectorstore.connection_lost", uri=self._uri, error=repr(exc))
                raise VectorStoreUnreachable("Milvus stopped answering") from exc
            raise

    return wrapper


class MilvusVectorStore:
    """VectorStore backed by Milvus (does I/O).

    It connects on the first call, not when built (#173): the API builds its
    store once, in the lifespan, so a Milvus that was down at that moment stayed
    unused until the API restarted. While Milvus is down every call raises
    `VectorStoreUnreachable`.

    Reconnecting is ours to do as well. MEASURED with pymilvus 3.0: when a
    connected Milvus stays down past the client's own retries, the client closes
    its channel, and every later call fails even after Milvus is back."""

    def __init__(self, *, uri: str, collection: str, dim: int) -> None:
        self._uri = uri
        self._connected: MilvusClient | None = None
        self._connecting = threading.Lock()
        self._retry_at = 0.0
        self._collection = collection
        self._dim = dim
        self._schema_checked = False

    @property
    def _client(self) -> MilvusClient:
        connected = self._connected  # read once: another thread may drop it
        if connected is not None:
            return connected
        with self._connecting:  # calls run on threads: one connects, the rest wait
            if self._connected is None:
                if time.monotonic() < self._retry_at:
                    raise VectorStoreUnreachable("Milvus is unreachable")
                try:
                    self._connected = MilvusClient(
                        uri=self._uri, timeout=CONNECT_TIMEOUT_S,
                        dedicated=True,  # a shared one would hand back the closed channel
                    )
                except Exception as exc:
                    self._retry_at = time.monotonic() + RECONNECT_SECONDS
                    log.warning("vectorstore.unreachable", uri=self._uri, error=repr(exc),
                                effect="retrieval degrades; the FOG path is unaffected")
                    raise VectorStoreUnreachable("Milvus is unreachable") from exc
            return self._connected

    def _drop_dead_client(self) -> bool:
        """After a failed call: whether the server is gone, rather than having
        refused the request. If it is, the next call connects afresh."""
        client = self._connected
        if client is None:
            return False
        try:
            client.get_server_version(timeout=CONNECT_TIMEOUT_S)
            return False
        except Exception:  # noqa: BLE001 - however it fails, it does not answer
            with contextlib.suppress(Exception):
                client.close()
            with self._connecting:
                if self._connected is client:
                    self._connected = None
            return True

    def _ensure_collection(self) -> None:
        """Schema v2: dense vector AND a BM25 sparse vector derived from `text`.

        The BM25 Function and the analyzer MUST be declared here, at creation
        -- Milvus cannot add either to a live collection. That is why this
        moved off the simple create_collection(dimension=...) form, and why
        the collection name is versioned in config rather than mutated."""
        if self._client.has_collection(self._collection, timeout=READ_TIMEOUT_S):
            self._check_schema()
            return

        schema = self._client.create_schema(auto_id=False)
        # ids are f"{doc_id}:{chunk_id}" -- a 36-char UUID, a colon, and a
        # short chunk id like s12/t3r7, so ~50 chars in practice. 512 is far
        # above that ceiling and costs nothing: max_length is a validation
        # bound, not an allocation.
        schema.add_field("id", DataType.VARCHAR, is_primary=True, max_length=512)
        schema.add_field("vector", DataType.FLOAT_VECTOR, dim=self._dim)
        schema.add_field(
            "text", DataType.VARCHAR, max_length=_TEXT_MAX_LENGTH,
            enable_analyzer=True, analyzer_params={"type": "standard"},
        )
        schema.add_field("sparse", DataType.SPARSE_FLOAT_VECTOR)
        schema.add_field("doc_id", DataType.VARCHAR, max_length=64)
        schema.add_field("chunk_id", DataType.VARCHAR, max_length=64)
        schema.add_field("section_type", DataType.VARCHAR, max_length=64, nullable=True)
        schema.add_field("heading", DataType.VARCHAR, max_length=1024, nullable=True)
        schema.add_field("page", DataType.INT64, nullable=True)
        schema.add_field("basis", DataType.VARCHAR, max_length=32)
        schema.add_field("kind", DataType.VARCHAR, max_length=16)
        schema.add_function(Function(
            name="text_bm25",
            input_field_names=["text"],
            output_field_names=["sparse"],
            function_type=FunctionType.BM25,
        ))

        index_params = self._client.prepare_index_params()
        index_params.add_index(
            field_name="vector", index_type="AUTOINDEX", metric_type="COSINE"
        )
        index_params.add_index(
            field_name="sparse", index_type="SPARSE_INVERTED_INDEX", metric_type="BM25"
        )
        self._client.create_collection(
            collection_name=self._collection, schema=schema, index_params=index_params
        )

    def _check_schema(self) -> None:
        """Refuse, loudly, to write v3 rows into a pre-v3 collection: Milvus
        would reject the unknown `basis`/`kind` fields row by row, and the
        message would not say that the fix is a new collection name plus a
        reindex. Checked once per process."""
        if self._schema_checked:
            return
        described = self._client.describe_collection(
            self._collection, timeout=READ_TIMEOUT_S)
        fields = described.get("fields", []) if isinstance(described, Mapping) else []
        names = {
            str(f.get("name")) for f in fields if isinstance(f, Mapping)
        }
        missing = _REQUIRED_FIELDS - names
        if missing:
            raise CollectionSchemaError(
                f"Milvus collection {self._collection!r} predates vector schema v3 "
                f"(missing {sorted(missing)}): set FDI_MILVUS_COLLECTION to a new "
                "name (default fdi_chunks_v3) and run `fdi-retrieval reindex`"
            )
        self._schema_checked = True

    @_reconnecting
    def upsert(self, items: list[Mapping[str, object]]) -> dict[str, object]:
        if not items:
            # No Milvus call at all for an empty batch -- creating a
            # collection for a document with nothing to store is an unforced
            # side effect. Mirrors IndexStage's own zero-chunk skip one layer
            # up (belt-and-suspenders: correct even if ever called directly).
            return {"upserted": 0}
        self._ensure_collection()
        rows = [
            {
                "id": item["id"],
                "vector": item["vector"],
                **dict(cast(Mapping[str, object], item.get("metadata") or {})),
            }
            for item in items
        ]
        self._client.upsert(collection_name=self._collection, data=rows)
        # Milvus writes are not immediately readable -- a search issued right
        # after upsert can see zero rows (verified against a real instance
        # while writing tests/integration/test_milvus_bm25.py). flush forces
        # the just-written data to become searchable before this call
        # returns, so callers (including tests) never need to sleep/poll.
        self._client.flush(self._collection)
        return {"upserted": len(items)}

    def _hits(self, raw: object) -> list[dict[str, object]]:
        rows = cast(list[list[Mapping[str, object]]], raw)
        if not rows:
            return []
        results: list[dict[str, object]] = []
        for hit in rows[0]:
            entity = dict(cast(Mapping[str, object], hit.get("entity", {})))
            results.append(
                {"id": hit["id"], "score": hit["distance"], "metadata": entity}
            )
        return results

    @_reconnecting
    def search(
        self, vector: list[float], k: int, *, filter: str = ""
    ) -> list[dict[str, object]]:
        if not self._client.has_collection(self._collection, timeout=READ_TIMEOUT_S):
            # Nothing has been indexed yet -- the same state FakeVectorStore
            # represents as an empty `_items` dict, not an error. Design
            # spec sec 2.8: fake and real must agree here explicitly.
            return []
        self._check_schema()
        with tracing.span("milvus.search", {"fdi.store": "milvus", "fdi.operation": "vector",
                                            "fdi.k": k}) as s:
            hits = self._hits(self._client.search(
                collection_name=self._collection,
                data=[vector],
                anns_field="vector",
                limit=k,
                filter=filter,
                output_fields=_OUTPUT_FIELDS,
                timeout=READ_TIMEOUT_S,
            ))
            tracing.set_attributes(s, {"fdi.hits": len(hits)})
            return hits

    @_reconnecting
    def search_text(
        self, query: str, k: int, *, filter: str = ""
    ) -> list[dict[str, object]]:
        """BM25 full-text search. `data` is RAW TEXT: Milvus tokenizes it with
        the collection's analyzer and scores against the sparse field
        server-side. No client-side embedding, no tokenization here."""
        if not self._client.has_collection(self._collection, timeout=READ_TIMEOUT_S):
            return []
        self._check_schema()
        with tracing.span("milvus.search", {"fdi.store": "milvus", "fdi.operation": "bm25",
                                            "fdi.k": k}) as s:
            hits = self._hits(self._client.search(
                collection_name=self._collection,
                data=[query],
                anns_field="sparse",
                limit=k,
                filter=filter,
                output_fields=_OUTPUT_FIELDS,
                timeout=READ_TIMEOUT_S,
            ))
            tracing.set_attributes(s, {"fdi.hits": len(hits)})
            return hits

    @_reconnecting
    def count(self) -> int:
        """Whole-collection row count, backing `GET /analytics`'s
        `chunk_count` (RT-9: the Postgres `chunk` table is gone; Milvus is
        now the only place a chunk count lives). No collection yet -> 0,
        the same "nothing indexed" state `search`/`search_text` already
        represent as an empty list rather than an error.

        `get_collection_stats` returns an untyped `Dict` keyed by stat name
        (pymilvus ships no py.typed marker, so this whole call is `Any` to
        mypy) -- `"row_count"` is the key pymilvus itself uses. The
        `int(...)` wrapper is what turns that `Any` into a statically-typed
        `int` for mypy --strict's `warn_return_any`, not a runtime no-op.
        """
        if not self._client.has_collection(self._collection, timeout=READ_TIMEOUT_S):
            return 0
        stats = self._client.get_collection_stats(
            self._collection, timeout=READ_TIMEOUT_S)
        return int(stats["row_count"])

    # Both deletes look up the Report's entries first, and read "Strong": with the
    # collection's own level they could miss what was written in the last seconds.

    @_reconnecting
    def delete_document(self, doc_id: str) -> None:
        entries = _entries_of(doc_id)
        if not self._client.has_collection(self._collection, timeout=READ_TIMEOUT_S):
            return
        self._client.delete(collection_name=self._collection, filter=entries,
                            consistency_level="Strong")

    @_reconnecting
    def delete_missing(self, doc_id: str, keep: Collection[str]) -> int:
        # Compared here, not in Milvus: `id not in [...]` would name every chunk of a
        # Report, and there is usually nothing to delete. Without a limit, a query with a
        # filter returns every match.
        entries = _entries_of(doc_id)
        if not self._client.has_collection(self._collection, timeout=READ_TIMEOUT_S):
            return 0
        found = self._client.query(
            collection_name=self._collection, filter=entries, output_fields=["id"],
            consistency_level="Strong", timeout=READ_TIMEOUT_S)
        missing = sorted({str(entry["id"]) for entry in found}.difference(keep))
        for start in range(0, len(missing), DELETE_BATCH):
            self._client.delete(
                collection_name=self._collection, ids=missing[start:start + DELETE_BATCH])
        return len(missing)

    @staticmethod
    def from_settings(settings: "Settings") -> "MilvusVectorStore | None":
        """The configured store; None when Milvus is not configured. Whether it
        answers is each call's concern: a Milvus that is down must neither fail
        the API's startup (MEASURED: it aborted, exit 134, and took down every
        route) nor read as unconfigured (`IndexStage` then recorded a skip that
        was cached as the stage's result)."""
        if not settings.milvus_uri:
            return None
        return MilvusVectorStore(
            uri=settings.milvus_uri,
            collection=settings.milvus_collection,
            dim=settings.embed_dim,
        )
