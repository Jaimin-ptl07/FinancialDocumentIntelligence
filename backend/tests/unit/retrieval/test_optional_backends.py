"""An optional backend that is not configured is a REPORTED outcome, not a crash.

Milvus is opt-in: `workers/tasks.py` registers `vector_store` only when
`from_settings` returns a client, and it returns None when unconfigured.
Reading `ctx.services[...]` directly once raised a bare KeyError -- which is how
every `graph_load` run failed back when Neo4j was the optional graph backend
(2 of 2, `KeyError('graph_store')`), reading as a pipeline defect when the truth
was simply that the backend was absent.

The graph store is no longer optional (it lives in Postgres, ADR-0026), so a
missing one is a composition bug and says so -- still never a bare KeyError.
"""

import pytest

from fdi.modules.documents import StageContext
from fdi.modules.retrieval.stages.graphload import GraphLoadStage
from fdi.modules.retrieval.stages.index import IndexStage

_ARTIFACTS = {
    "graph": {"nodes": [{"id": "s0", "type": "section"}], "edges": []},
    "embedding": {"chunks": [{"chunk_id": "c0", "vector": [0.1, 0.2]}]},
    "chunks": {"chunks": [{"chunk_id": "c0", "section_type": "pl", "page": 1}]},
    "basis": {"regions": [], "default_basis": "unknown"},
}


def _ctx(**services: object) -> StageContext:
    async def read(_doc_id: str, stage: str) -> object:
        return _ARTIFACTS[stage]

    return StageContext(doc_id="d1", read_artifact=read, services=services)


@pytest.mark.asyncio
async def test_graph_load_without_a_graph_store_names_the_composition_bug():
    with pytest.raises(RuntimeError, match="no graph_store in the stage services"):
        await GraphLoadStage().run(_ctx())


@pytest.mark.asyncio
async def test_index_without_milvus_reports_a_skip_instead_of_raising():
    receipt = await IndexStage().run(_ctx())

    assert receipt == {
        "schema_version": 1, "upserted": 0,
        "skipped": "vector_store not configured",
    }


@pytest.mark.asyncio
async def test_a_configured_backend_is_still_used():
    """The guard must not swallow a store that IS present."""
    loaded: list[tuple[int, int]] = []

    class Store:
        async def load(self, nodes, edges):
            loaded.append((len(nodes), len(edges)))
            return {"loaded_nodes": len(nodes), "loaded_edges": len(edges)}

    receipt = await GraphLoadStage().run(_ctx(graph_store=Store()))

    assert loaded == [(1, 0)]
    assert receipt["loaded_nodes"] == 1
    assert "skipped" not in receipt


def test_an_unreachable_milvus_degrades_instead_of_failing_the_api():
    """MEASURED: milvus aborted (exit 134) and the API then failed startup in a
    loop, taking down every route -- including the FOG screens, which use no
    vector store at all. `MilvusClient.__init__` opens a gRPC channel and raises
    when the server is not answering, and that call sits inside the lifespan.

    This codebase already holds that an unconfigured optional backend is a
    reportable outcome, not an exception. Unreachable is the same kind of fact."""
    from fdi.modules.retrieval.infrastructure.milvus import MilvusVectorStore

    class Settings:
        milvus_uri = "http://127.0.0.1:1"  # nothing listens here
        milvus_collection = "c"
        embed_dim = 4

    assert MilvusVectorStore.from_settings(Settings()) is None  # type: ignore[arg-type]


def test_an_unconfigured_milvus_is_still_none():
    from fdi.modules.retrieval.infrastructure.milvus import MilvusVectorStore

    class Settings:
        milvus_uri = ""
        milvus_collection = "c"
        embed_dim = 4

    assert MilvusVectorStore.from_settings(Settings()) is None  # type: ignore[arg-type]
