"""BM25 against a REAL Milvus. Carries the `milvus` marker: skipped unless
FDI_MILVUS_URI is set and reachable.

A fake cannot establish the claim this whole sub-project rests on -- that
BM25 ranking actually discriminates by term overlap -- so this is the one
test that must run against the real engine.
"""
import os
import uuid
from collections.abc import Iterator

import pytest

from fdi.modules.retrieval.infrastructure.milvus import MilvusVectorStore
from fdi.modules.retrieval.ports.vector import VectorStoreUnreachable

pytestmark = pytest.mark.milvus

# Captured at COLLECTION time, deliberately -- tests/conftest.py's autouse
# `_isolate_fdi_env` clears every FDI_* var from os.environ before each
# test's own fixtures run (so a developer's unrelated FDI_FOO does not leak
# into unrelated tests), which would erase FDI_MILVUS_URI before a
# function-scoped fixture body could read it via os.environ.get. Reading it
# once at import time, before any fixture executes, sidesteps that without
# touching conftest.py.
_MILVUS_URI = os.environ.get("FDI_MILVUS_URI")


def _row(chunk: str, vector: list[float], text: str, *, doc_id: str = "d1",
         page: int = 1) -> dict[str, object]:
    """One chunk row with every field vector schema v3 (S4) requires: Milvus
    rejects a row without `basis` and `kind` (#151)."""
    return {"id": f"{doc_id}:{chunk}", "vector": vector, "metadata": {
        "text": text, "doc_id": doc_id, "chunk_id": chunk, "heading": None,
        "section_type": None, "page": page, "basis": "consolidated", "kind": "passage"}}


@pytest.fixture
def store() -> Iterator[MilvusVectorStore]:
    if not _MILVUS_URI:
        pytest.skip("FDI_MILVUS_URI not set")
    # SET but UNREACHABLE is a third state, and it is the normal one on a
    # developer host: the configured URI is `milvus:19530`, the compose-network
    # name that api/worker resolve and the host cannot. Constructing the store
    # connects, so without this guard the fixture raises and pytest reports an
    # ERROR on a test that never ran -- even when `-m "not integration"`
    # deselects it. Skipping keeps "the backend is not available here" distinct
    # from "the code under test is broken".
    collection = f"test_bm25_{uuid.uuid4().hex[:8]}"
    try:
        store = MilvusVectorStore(uri=_MILVUS_URI, collection=collection, dim=4)
        store.count()  # it connects on first use
    except VectorStoreUnreachable as exc:  # pragma: no cover - environment-dependent
        pytest.skip(f"Milvus unreachable at {_MILVUS_URI}: {exc}")
    try:
        yield store
    finally:
        store._client.drop_collection(collection)


def test_bm25_ranks_by_term_overlap_against_real_milvus(
    store: MilvusVectorStore,
) -> None:
    store.upsert([
        _row("s0", [1.0, 0.0, 0.0, 0.0], "revenue from operations and other income total"),
        _row("s1", [0.0, 1.0, 0.0, 0.0], "revenue only", page=2),
        _row("s2", [0.0, 0.0, 1.0, 0.0], "entirely unrelated governance narrative", page=3),
    ])
    hits = store.search_text("revenue from operations", 10)
    ids = [h["id"] for h in hits]
    assert ids[0] == "d1:s0", f"expected the 3-term match first, got {ids}"
    assert "d1:s2" not in ids, "a zero-overlap chunk must not be returned"


def test_bm25_filter_scopes_to_one_document(store: MilvusVectorStore) -> None:
    store.upsert([
        _row("s0", [1.0, 0.0, 0.0, 0.0], "revenue from operations", doc_id="a"),
        _row("s0", [0.0, 1.0, 0.0, 0.0], "revenue from operations", doc_id="b"),
    ])
    hits = store.search_text("revenue from operations", 10, filter='doc_id in ["a"]')
    assert [h["id"] for h in hits] == ["a:s0"]


def test_what_is_not_among_the_present_chunks_is_deleted(store: MilvusVectorStore) -> None:
    text = "revenue from operations"
    store.upsert([_row(chunk, [1.0, 0.0, 0.0, 0.0], text, doc_id=doc)
                  for doc in ("a", "b") for chunk in ("s0", "s1", "s2")])
    # At once: what was written last is not overlooked.
    assert store.delete_missing("a", {"a:s1"}) == 2
    assert store.delete_missing("a", {"a:s1"}) == 0
    left = store._client.query(
        collection_name=store._collection, filter='doc_id in ["a", "b"]',
        output_fields=["id"], consistency_level="Strong")
    assert {row["id"] for row in left} == {"a:s1", "b:s0", "b:s1", "b:s2"}

    store.upsert([_row("s5", [1.0, 0.0, 0.0, 0.0], text, doc_id="a")])
    store.delete_document("a")
    left = store._client.query(
        collection_name=store._collection, filter='doc_id == "a"',
        output_fields=["id"], consistency_level="Strong")
    assert list(left) == []
