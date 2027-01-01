"""`graph_load` as a step: Postgres holds the Report's present graph (E2 spec sec 6.3)."""

from fdi.modules.documents.pipeline.registry import StageRegistry
from fdi.modules.documents.pipeline.resolver import DagResolver
from fdi.modules.retrieval.ports.graph import FakeGraphStore
from fdi.modules.retrieval.stages.graphload import GraphLoadStage
from tests.unit.documents.test_run_step import Stage, Worker, worker  # noqa: F401


async def test_a_graph_that_is_as_before_is_loaded_again(worker: Worker) -> None:  # noqa: F811
    """A, then B, then A: the receipt of the first A is stored, and the store holds B."""
    graph, store = Stage("graph"), FakeGraphStore()
    worker.registry = StageRegistry()
    worker.registry.register(graph)
    worker.registry.register(GraphLoadStage())
    worker.resolver = DagResolver(worker.registry.all())
    worker.services["graph_store"] = store

    for version, node in enumerate(("a", "b", "a"), start=1):
        graph.version = version
        graph.output = {"nodes": [{"id": node, "type": "section"}], "edges": []}
        await worker.request("graph")
        await worker.drain()
        assert [n["id"] for n in store.loaded_nodes] == [f"doc:{node}"]
