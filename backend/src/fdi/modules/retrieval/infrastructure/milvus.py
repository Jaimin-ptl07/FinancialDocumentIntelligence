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

import re
from collections.abc import Mapping
from typing import cast

import structlog
from pymilvus import DataType, Function, FunctionType, MilvusClient

from fdi.core.config import Settings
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


class MilvusVectorStore:
    """VectorStore backed by Milvus (does I/O)."""

    def __init__(self, *, uri: str, collection: str, dim: int) -> None:
        self._client = MilvusClient(uri=uri)
        self._collection = collection
        self._dim = dim
        self._schema_checked = False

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

    def delete_document(self, doc_id: str) -> None:
        # The id is interpolated into a filter expression: refuse anything
        # that is not a plain document id rather than quote-escape it.
        if not _DOC_ID_RE.fullmatch(doc_id):
            raise ValueError(f"not a document id: {doc_id!r}")
        if not self._client.has_collection(self._collection, timeout=READ_TIMEOUT_S):
            return
        self._client.delete(collection_name=self._collection, filter=f'doc_id == "{doc_id}"')

    @staticmethod
    def from_settings(settings: "Settings") -> "MilvusVectorStore | None":
        """The configured store, or None.

        UNCONFIGURED and UNREACHABLE both yield None, deliberately.
        `MilvusClient.__init__` opens a gRPC channel and raises when the
        server is not answering, and this runs inside the API's lifespan --
        so a Milvus that is merely DOWN took the whole API down with it, and
        with it every route that has nothing to do with vectors. MEASURED:
        milvus aborted (exit 134) and the API then failed startup in a loop,
        blocking the FOG screens, which use no vector store at all.

        This codebase already holds that "an unconfigured optional backend is
        a reportable outcome, not a KeyError" (IndexStage returns
        `{skipped: "vector_store not configured"}`). Unreachable is the same
        kind of fact and gets the same treatment: callers already handle None,
        and /health still probes and reports the truth."""
        if not settings.milvus_uri:
            return None
        try:
            return MilvusVectorStore(
                uri=settings.milvus_uri,
                collection=settings.milvus_collection,
                dim=settings.embed_dim,
            )
        except Exception:  # noqa: BLE001 - an optional backend may not fail the app
            log.warning(
                "vectorstore.unreachable",
                uri=settings.milvus_uri,
                effect="retrieval degrades; the FOG path is unaffected",
            )
            return None
