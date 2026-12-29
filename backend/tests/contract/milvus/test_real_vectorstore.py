"""Opt-in smoke test against a real Milvus instance.

Skipped unless FDI_MILVUS_URI is set. Never runs in CI or in an unconfigured
environment. The skipif marker is evaluated at collection time and does not
touch the network, so collection is always safe.

Self-contained (#151): it needs FDI_MILVUS_URI and nothing else, and it never
writes outside a throwaway collection it drops afterwards.

- It used to build the full Settings from the FDI_ environment captured at
  collection, so it failed with "auth_secret: Field required" (or any other
  required field) unless the developer's environment held a complete app
  config. Worse, importing pymilvus runs `load_dotenv()`, which walks up from
  the *venv's* path and can load another clone's real `.env`: the test then
  ran against whatever app config that file held.
- Its first test upserted smoke rows into the *configured* collection, i.e. the
  live chunk index of whatever stack the URI pointed at.
- Its rows lacked the fields vector schema v3 (S4) requires (`text`, `basis`,
  `kind`), so Milvus rejected the upsert.
"""

import os
import uuid
from collections.abc import Iterator

import pytest

from fdi.core.config import Settings
from fdi.modules.facts.domain.evidence import scope_filter_expression
from fdi.modules.retrieval.infrastructure.milvus import MilvusVectorStore
from fdi.modules.retrieval.ports.vector import VectorStoreUnreachable

pytestmark = [
    pytest.mark.milvus,
    pytest.mark.skipif(
        not os.getenv("FDI_MILVUS_URI"),
        reason="Milvus not configured",
    ),
]

# Captured at COLLECTION time, which is the only moment it still exists:
# tests/conftest.py::_isolate_fdi_env deletes every FDI_ var before each test.
_MILVUS_URI = os.environ.get("FDI_MILVUS_URI", "")
# The production embedding size, so the smoke test exercises the real shape.
_DIM: int = Settings.model_fields["embed_dim"].default


def _row(doc_id: str, chunk: str, vector: list[float], text: str, *,
         basis: str = "consolidated", kind: str = "passage") -> dict[str, object]:
    return {"id": f"{doc_id}:{chunk}", "vector": vector, "metadata": {
        "text": text, "doc_id": doc_id, "chunk_id": chunk, "heading": None,
        "section_type": None, "page": 1, "basis": basis, "kind": kind}}


@pytest.fixture
def store() -> Iterator[MilvusVectorStore]:
    # FDI_MILVUS_URI is often `milvus:19530` -- the COMPOSE-NETWORK name, which
    # is correct for the api/worker containers and unresolvable from the host.
    # An unreachable server skips rather than reporting a defect in code it
    # never reached. Point FDI_MILVUS_URI at localhost:19530 to actually run it.
    collection = f"fdi_contract_{uuid.uuid4().hex[:12]}"
    try:
        store = MilvusVectorStore(uri=_MILVUS_URI, collection=collection, dim=_DIM)
        store.count()  # it connects on first use
    except VectorStoreUnreachable as exc:  # pragma: no cover - environment-dependent
        pytest.skip(f"Milvus unreachable at {_MILVUS_URI}: {exc}")
    try:
        yield store
    finally:
        store._client.drop_collection(collection)


def test_real_upsert_and_search_finds_the_match(store: MilvusVectorStore) -> None:
    doc_id = f"sp14-smoke-{uuid.uuid4().hex[:8]}"
    match_vector = [1.0] + [0.0] * (_DIM - 1)
    other_vector = [0.0] * (_DIM - 1) + [1.0]
    receipt = store.upsert([
        _row(doc_id, "s0", match_vector, "Balance Sheet"),
        _row(doc_id, "s1", other_vector, "Notes"),
    ])
    assert receipt == {"upserted": 2}

    hits = store.search(match_vector, k=1)
    assert hits[0]["id"] == f"{doc_id}:s0"


def test_real_milvus_filters_by_basis_and_kind(store: MilvusVectorStore) -> None:
    """S4 (vector schema v3): a basis/kind-scoped search is filtered BY
    MILVUS -- the rows that do not match never leave the server."""
    vector = [1.0] + [0.0] * (_DIM - 1)
    rows = [
        ("s0", "consolidated", "passage"), ("t0", "consolidated", "table"),
        ("s1", "standalone", "passage"), ("s2", "unknown", "passage"),
    ]
    store.upsert([
        _row("doc1", chunk, vector, f"revenue from operations {chunk}", basis=basis, kind=kind)
        for chunk, basis, kind in rows
    ])
    consolidated = store.search(vector, 10, filter=scope_filter_expression(
        doc_ids=["doc1"], bases=["consolidated"]))
    assert {h["id"] for h in consolidated} == {"doc1:s0", "doc1:t0"}
    tables = store.search_text("revenue", 10, filter=scope_filter_expression(kinds=["table"]))
    assert {h["id"] for h in tables} == {"doc1:t0"}
    assert {h["metadata"]["basis"] for h in tables} == {"consolidated"}  # type: ignore[index]
