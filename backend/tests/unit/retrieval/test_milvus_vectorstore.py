from typing import cast

import pytest

from fdi.modules.retrieval.infrastructure import milvus as vs
from tests.conftest import TEST_SIGNING_SECRET


def test_milvus_store_creates_collection_then_upserts(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: dict[str, object] = {}

    class _FakeSchema:
        def __init__(self) -> None:
            self.fields: list[dict[str, object]] = []
            self.functions: list[object] = []

        def add_field(self, field_name: str, datatype: object, **kw: object) -> None:
            self.fields.append({"name": field_name, "type": datatype, **kw})

        def add_function(self, fn: object) -> None:
            self.functions.append(fn)

    class _FakeIndexParams:
        def __init__(self) -> None:
            self.indexes: list[dict[str, object]] = []

        def add_index(self, field_name: str, **kw: object) -> None:
            self.indexes.append({"field_name": field_name, **kw})

    class _FakeClient:
        def __init__(self, uri: str, **kw: object) -> None:
            calls["uri"] = uri
            self._exists = False

        def has_collection(self, collection_name: str, **kw: object) -> bool:
            calls["has_collection_name"] = collection_name
            return self._exists

        def create_schema(self, **kw: object) -> _FakeSchema:
            return _FakeSchema()

        def prepare_index_params(self) -> _FakeIndexParams:
            return _FakeIndexParams()

        def create_collection(self, **kwargs: object) -> None:
            calls["create_collection"] = kwargs
            self._exists = True

        def describe_collection(self, name: str, **kw: object) -> dict[str, object]:
            return {"fields": [{"name": n} for n in ("id", "basis", "kind")]}

        def upsert(self, **kwargs: object) -> None:
            calls["upsert"] = kwargs

        def flush(self, collection_name: str) -> None:
            calls["flush_collection_name"] = collection_name

        def search(self, **kwargs: object) -> list[list[dict[str, object]]]:
            calls["search"] = kwargs
            return [[{"id": "doc1:s0", "distance": 0.99, "entity": {"heading": "Balance Sheet"}}]]

    monkeypatch.setattr(vs, "MilvusClient", _FakeClient)

    store = vs.MilvusVectorStore(uri="http://h:19530", collection="fdi_sections", dim=4)
    receipt = store.upsert(
        [
            {
                "id": "doc1:s0",
                "vector": [0.1, 0.2, 0.3, 0.4],
                "metadata": {"heading": "Balance Sheet"},
            }
        ]
    )
    assert receipt == {"upserted": 1}
    assert calls["create_collection"]["collection_name"] == "fdi_sections"

    # schema-based creation (schema v2), not the old dimension=/metric_type=
    # top-level kwargs -- the BM25 function and analyzer can only be declared
    # at creation time, which forced this off the simple create_collection form.
    schema = cast(_FakeSchema, calls["create_collection"]["schema"])
    names = {f["name"] for f in schema.fields}
    assert {"id", "vector", "text", "sparse", "doc_id", "chunk_id", "basis", "kind",
            "section_type", "heading", "page"} <= names
    assert len(schema.functions) == 1

    index_params = cast(_FakeIndexParams, calls["create_collection"]["index_params"])
    index_field_names = {i["field_name"] for i in index_params.indexes}
    assert index_field_names == {"vector", "sparse"}

    assert calls["upsert"]["data"] == [
        {"id": "doc1:s0", "vector": [0.1, 0.2, 0.3, 0.4], "heading": "Balance Sheet"}
    ]

    hits = store.search([0.1, 0.2, 0.3, 0.4], 1)
    assert hits == [{"id": "doc1:s0", "score": 0.99, "metadata": {"heading": "Balance Sheet"}}]
    assert calls["search"]["limit"] == 1
    assert calls["search"]["anns_field"] == "vector"
    # NEVER ["*"]: Milvus refuses to output a sparse vector field
    assert "*" not in cast(list[str], calls["search"]["output_fields"])


def test_milvus_store_skips_empty_upsert(monkeypatch: pytest.MonkeyPatch) -> None:
    touched: list[str] = []

    class _FakeClient:
        def __init__(self, uri: str, **kw: object) -> None:
            pass

        def has_collection(self, name: str, **kw: object) -> bool:
            touched.append("has_collection")
            return False

        def create_collection(self, **kwargs: object) -> None:
            touched.append("create_collection")

        def upsert(self, **kwargs: object) -> None:
            touched.append("upsert")

    monkeypatch.setattr(vs, "MilvusClient", _FakeClient)
    store = vs.MilvusVectorStore(uri="http://h:19530", collection="fdi_sections", dim=4)
    assert store.upsert([]) == {"upserted": 0}
    assert touched == []


def test_milvus_store_search_returns_empty_when_collection_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _FakeClient:
        def __init__(self, uri: str, **kw: object) -> None:
            pass

        def has_collection(self, name: str, **kw: object) -> bool:
            return False

    monkeypatch.setattr(vs, "MilvusClient", _FakeClient)
    store = vs.MilvusVectorStore(uri="http://h:19530", collection="fdi_sections", dim=4)
    assert store.search([0.1, 0.2, 0.3, 0.4], k=5) == []


def test_from_settings_none_when_unconfigured() -> None:
    from fdi.core.config import Settings
    from fdi.modules.retrieval.infrastructure.milvus import MilvusVectorStore

    s = Settings(
        database_url="postgresql+asyncpg://u:p@h:5432/db",
        broker_url="amqp://guest:guest@h:5672/%2F", result_backend="redis://h:6379/0",
        s3_endpoint="h:9000", s3_access_key="ak", s3_secret_key="sk",
        auth_secret=TEST_SIGNING_SECRET,
    )
    assert MilvusVectorStore.from_settings(s) is None


def test_ensure_collection_declares_bm25_function_and_sparse_index(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created: dict[str, object] = {}

    class _FakeSchema:
        def __init__(self) -> None:
            self.fields: list[dict[str, object]] = []
            self.functions: list[object] = []

        def add_field(self, field_name: str, datatype: object, **kw: object) -> None:
            self.fields.append({"name": field_name, "type": datatype, **kw})

        def add_function(self, fn: object) -> None:
            self.functions.append(fn)

    class _FakeIndexParams:
        def __init__(self) -> None:
            self.indexes: list[dict[str, object]] = []

        def add_index(self, field_name: str, **kw: object) -> None:
            self.indexes.append({"field_name": field_name, **kw})

    class _FakeClient:
        def __init__(self, uri: str, **kw: object) -> None:
            pass

        def has_collection(self, collection_name: str, **kw: object) -> bool:
            return False

        def create_schema(self, **kw: object) -> _FakeSchema:
            return _FakeSchema()

        def prepare_index_params(self) -> _FakeIndexParams:
            return _FakeIndexParams()

        def create_collection(self, **kw: object) -> None:
            created.update(kw)
            created["functions_at_create"] = len(cast(_FakeSchema, kw["schema"]).functions)

        def upsert(self, **kw: object) -> None:
            pass

        def flush(self, collection_name: str) -> None:
            pass

    monkeypatch.setattr(vs, "MilvusClient", _FakeClient)
    # dim=4, not 384: a hardcoded self._dim would still pass every assertion
    # below unless the schema's `vector` field dim is checked against the
    # exact value the constructor was given.
    store = vs.MilvusVectorStore(uri="http://x", collection="c", dim=4)
    store.upsert([{"id": "d:s1", "vector": [0.0] * 4, "metadata": {"text": "hello"}}])

    schema = created["schema"]
    names = {f["name"] for f in schema.fields}
    assert {"id", "vector", "text", "sparse", "doc_id", "chunk_id", "basis", "kind",
            "section_type", "heading", "page"} <= names

    vector_field = next(f for f in schema.fields if f["name"] == "vector")
    assert vector_field["dim"] == 4

    text_field = next(f for f in schema.fields if f["name"] == "text")
    assert text_field["enable_analyzer"] is True

    # the BM25 function must be declared BEFORE create_collection -- it cannot
    # be added to a live collection. `_FakeClient.create_collection` snapshots
    # the function count AT THE MOMENT it is called, so this actually enforces
    # ordering (schema.functions alone would still be 1 even if add_function
    # ran after create_collection, since _FakeSchema is a shared mutable
    # object captured by reference).
    assert len(schema.functions) == 1
    assert created["functions_at_create"] == 1, (
        "the BM25 Function must be declared BEFORE create_collection -- "
        "Milvus cannot add one to a live collection"
    )

    index_params = created["index_params"]
    sparse_index = next(i for i in index_params.indexes if i["field_name"] == "sparse")
    assert sparse_index["index_type"] == "SPARSE_INVERTED_INDEX"
    assert sparse_index["metric_type"] == "BM25"
    dense_index = next(i for i in index_params.indexes if i["field_name"] == "vector")
    assert dense_index["metric_type"] == "COSINE"


def test_search_text_passes_raw_text_and_explicit_output_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, object] = {}

    class _FakeClient:
        def __init__(self, uri: str, **kw: object) -> None:
            pass

        def has_collection(self, collection_name: str, **kw: object) -> bool:
            return True

        def describe_collection(self, name: str, **kw: object) -> dict[str, object]:
            return {"fields": [{"name": "basis"}, {"name": "kind"}]}

        def search(self, **kw: object) -> list[list[dict[str, object]]]:
            seen.update(kw)
            return [[{"id": "d:s1", "distance": 3.5,
                      "entity": {"text": "revenue", "page": 7}}]]

    monkeypatch.setattr(vs, "MilvusClient", _FakeClient)
    store = vs.MilvusVectorStore(uri="http://x", collection="c", dim=384)
    hits = store.search_text("revenue from operations", 5, filter='doc_id == "d"')

    assert seen["data"] == ["revenue from operations"]   # raw text, NOT a vector
    assert seen["anns_field"] == "sparse"
    assert seen["filter"] == 'doc_id == "d"'
    # NEVER ["*"]: Milvus refuses to output a sparse vector field
    assert "*" not in cast(list[str], seen["output_fields"])
    assert "sparse" not in cast(list[str], seen["output_fields"])
    assert "text" in cast(list[str], seen["output_fields"])
    assert hits == [{"id": "d:s1", "score": 3.5,
                     "metadata": {"text": "revenue", "page": 7}}]


def test_search_text_missing_collection_returns_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _FakeClient:
        def __init__(self, uri: str, **kw: object) -> None:
            pass

        def has_collection(self, collection_name: str, **kw: object) -> bool:
            return False

    monkeypatch.setattr(vs, "MilvusClient", _FakeClient)
    store = vs.MilvusVectorStore(uri="http://x", collection="c", dim=384)
    assert store.search_text("anything", 5) == []


def test_a_pre_v3_collection_is_refused_with_the_fix_in_the_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """S4: writing v3 rows into a collection without `basis`/`kind` must
    fail loudly, naming the fix -- not row by row deep inside Milvus."""
    import fdi.modules.retrieval.infrastructure.milvus as vs

    class _FakeClient:
        def __init__(self, uri: str, **kw: object) -> None:
            pass

        def has_collection(self, collection_name: str, **kw: object) -> bool:
            return True

        def describe_collection(self, name: str, **kw: object) -> dict[str, object]:
            return {"fields": [{"name": "id"}, {"name": "text"}]}

    monkeypatch.setattr(vs, "MilvusClient", _FakeClient)
    store = vs.MilvusVectorStore(uri="http://h:19530", collection="fdi_chunks_v2", dim=4)
    with pytest.raises(vs.CollectionSchemaError, match="fdi-retrieval reindex"):
        store.upsert([{"id": "d:s0", "vector": [0.0] * 4, "metadata": {}}])
    with pytest.raises(vs.CollectionSchemaError):
        store.search([0.0] * 4, 5)


def test_delete_document_refuses_a_non_id(monkeypatch: pytest.MonkeyPatch) -> None:
    import fdi.modules.retrieval.infrastructure.milvus as vs

    class _FakeClient:
        def __init__(self, uri: str, **kw: object) -> None:
            pass

    monkeypatch.setattr(vs, "MilvusClient", _FakeClient)
    store = vs.MilvusVectorStore(uri="http://h:19530", collection="c", dim=4)
    with pytest.raises(ValueError, match="not a document id"):
        store.delete_document('x" or doc_id != "')


def test_every_read_carries_a_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    """pymilvus waits for ever without one: a paused Milvus hung a search
    until it was unpaused (measured 2026-12-24)."""
    timeouts: dict[str, object] = {}

    class _FakeClient:
        def __init__(self, uri: str, **kw: object) -> None:
            pass

        def has_collection(self, collection_name: str, **kw: object) -> bool:
            timeouts["has_collection"] = kw.get("timeout")
            return True

        def describe_collection(self, name: str, **kw: object) -> dict[str, object]:
            timeouts["describe_collection"] = kw.get("timeout")
            return {"fields": [{"name": "basis"}, {"name": "kind"}]}

        def search(self, **kw: object) -> list[list[dict[str, object]]]:
            timeouts[f"search:{kw['anns_field']}"] = kw.get("timeout")
            return [[]]

        def get_collection_stats(self, name: str, **kw: object) -> dict[str, object]:
            timeouts["get_collection_stats"] = kw.get("timeout")
            return {"row_count": 0}

    monkeypatch.setattr(vs, "MilvusClient", _FakeClient)
    store = vs.MilvusVectorStore(uri="http://x", collection="c", dim=4)
    store.search([0.0] * 4, 5)
    store.search_text("q", 5)
    store.count()
    assert timeouts == dict.fromkeys(
        ["has_collection", "describe_collection", "search:vector", "search:sparse",
         "get_collection_stats"], vs.READ_TIMEOUT_S)


class _Entries:
    """A client that holds these entries of one Report."""

    def __init__(self, ids: list[str]) -> None:
        self.ids = ids
        self.queries: list[dict[str, object]] = []
        self.deletes: list[dict[str, object]] = []

    def has_collection(self, collection_name: str, **kw: object) -> bool:
        return True

    def query(self, **kw: object) -> list[dict[str, object]]:
        self.queries.append(kw)
        return [{"id": i} for i in self.ids]

    def delete(self, **kw: object) -> None:
        self.deletes.append(kw)


def _store_over(monkeypatch: pytest.MonkeyPatch, client: object) -> vs.MilvusVectorStore:
    monkeypatch.setattr(vs, "MilvusClient", lambda uri, **kw: client)
    return vs.MilvusVectorStore(uri="http://x", collection="c", dim=4)


def test_delete_missing_deletes_by_id_what_is_not_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _Entries(["d:s2", "d:s0", "d:s1"])
    assert _store_over(monkeypatch, client).delete_missing("d", {"d:s1", "d:s7"}) == 2
    [query] = client.queries
    assert query == {"collection_name": "c", "filter": 'doc_id == "d"', "output_fields": ["id"],
                     "consistency_level": "Strong", "timeout": vs.READ_TIMEOUT_S}
    assert client.deletes == [{"collection_name": "c", "ids": ["d:s0", "d:s2"]}]


def test_delete_missing_sends_no_delete_when_nothing_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _Entries(["d:s0"])
    assert _store_over(monkeypatch, client).delete_missing("d", ["d:s0"]) == 0
    assert client.deletes == []


def test_delete_missing_names_a_limited_number_of_entries_at_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(vs, "DELETE_BATCH", 2)
    client = _Entries([f"d:s{i}" for i in range(5)])
    assert _store_over(monkeypatch, client).delete_missing("d", []) == 5
    assert [d["ids"] for d in client.deletes] == [["d:s0", "d:s1"], ["d:s2", "d:s3"], ["d:s4"]]


def test_delete_missing_without_a_collection(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _Entries(["d:s0"])
    monkeypatch.setattr(client, "has_collection", lambda *a, **kw: False)
    assert _store_over(monkeypatch, client).delete_missing("d", []) == 0
    assert client.queries == client.deletes == []


def test_delete_missing_refuses_a_non_id(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _Entries(["d:s0"])
    with pytest.raises(ValueError, match="not a document id"):
        _store_over(monkeypatch, client).delete_missing('x" or doc_id != "', [])
    assert client.queries == client.deletes == []


def test_delete_document_sees_what_was_just_written(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _Entries([])
    _store_over(monkeypatch, client).delete_document("d")
    assert client.deletes == [{"collection_name": "c", "filter": 'doc_id == "d"',
                               "consistency_level": "Strong"}]
