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
from pymilvus import MilvusException

from fdi.modules.documents import StageContext
from fdi.modules.retrieval.infrastructure import milvus as vs
from fdi.modules.retrieval.ports.vector import VectorStoreUnreachable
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


class _Settings:
    milvus_uri = "http://milvus.test:19530"
    milvus_collection = "c"
    embed_dim = 4


class _Milvus:
    """The server: refuses clients while `up` is False."""

    def __init__(self) -> None:
        self.up = False
        self.attempts = 0
        milvus = self

        class Client:
            def __init__(self, uri: str, **kw: object) -> None:
                milvus.attempts += 1
                if not milvus.up:
                    raise MilvusException(message=f"Fail connecting to server on {uri}")

                self.closed = False

            def has_collection(self, name: str, **kw: object) -> bool:
                self._call()
                if name == "refused":
                    raise MilvusException(message="invalid request")
                return False

            def get_server_version(self, **kw: object) -> str:
                self._call()
                return "2.6"

            def _call(self) -> None:
                # What pymilvus 3.0 does: when its own reconnect fails, it
                # closes the channel and never opens another.
                if not milvus.up:
                    self.closed = True
                if self.closed:
                    raise MilvusException(message="Cannot invoke RPC on closed channel!")

            def close(self) -> None:
                self.closed = True

        self.client = Client


@pytest.fixture
def milvus(monkeypatch: pytest.MonkeyPatch) -> _Milvus:
    server = _Milvus()
    monkeypatch.setattr(vs, "MilvusClient", server.client)
    return server


def _store() -> vs.MilvusVectorStore:
    store = vs.MilvusVectorStore.from_settings(_Settings())  # type: ignore[arg-type]
    assert store is not None
    return store


def test_an_unreachable_milvus_neither_fails_nor_delays_the_boot(milvus: _Milvus) -> None:
    """MEASURED: milvus aborted (exit 134) and the API then failed startup in a
    loop, taking down every route. So building the store, which happens inside
    the lifespan, never talks to the server."""
    _store()
    assert milvus.attempts == 0


def test_search_recovers_once_milvus_is_back(
    milvus: _Milvus, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#173: a store built while Milvus was down stayed absent until a restart."""
    now = [100.0]
    monkeypatch.setattr(vs.time, "monotonic", lambda: now[0])
    store = _store()
    with pytest.raises(VectorStoreUnreachable):
        store.search([0.0] * 4, 5)
    milvus.up = True
    now[0] += vs.RECONNECT_SECONDS
    assert store.search([0.0] * 4, 5) == []
    assert store.count() == 0
    assert milvus.attempts == 2  # one client from then on


def test_search_recovers_when_a_connected_milvus_crashes_and_returns(milvus: _Milvus) -> None:
    milvus.up = True
    store = _store()
    assert store.count() == 0
    milvus.up = False
    with pytest.raises(VectorStoreUnreachable):
        store.count()
    milvus.up = True
    assert store.count() == 0
    assert milvus.attempts == 2


def test_a_request_milvus_refuses_keeps_its_error_and_the_connection(milvus: _Milvus) -> None:
    milvus.up = True
    store = _store()
    store._collection = "refused"
    for _ in range(2):
        with pytest.raises(MilvusException, match="invalid request"):
            store.count()
    assert milvus.attempts == 1


def test_calls_right_after_a_failed_connect_fail_without_waiting_for_another(
    milvus: _Milvus,
) -> None:
    """A connect to a dead server blocks for seconds; an outage must not cost
    every tool call and request that long."""
    store = _store()
    for _ in range(3):
        with pytest.raises(VectorStoreUnreachable):
            store.count()
    assert milvus.attempts == 1


@pytest.mark.asyncio
async def test_indexing_during_an_outage_fails_instead_of_recording_a_skip(
    milvus: _Milvus,
) -> None:
    """#173: the skip was cached as the stage's result, so the Report stayed
    out of search even after a reprocess."""
    with pytest.raises(VectorStoreUnreachable):
        await IndexStage().run(_ctx(vector_store=_store()))


def test_an_unconfigured_milvus_is_still_none():
    class Settings:
        milvus_uri = ""
        milvus_collection = "c"
        embed_dim = 4

    assert vs.MilvusVectorStore.from_settings(Settings()) is None  # type: ignore[arg-type]
