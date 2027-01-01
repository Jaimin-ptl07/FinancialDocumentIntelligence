"""GraphLoadStage: a DERIVED stage that projects the SP-9 graph artifact
(nodes/edges) into the GraphStore -- Postgres `graph_node`/`graph_edge` since
v3 (ADR-0026; Neo4j before). Its artifact is a small, deterministic receipt
(node/edge counts); the load is the side effect and the point.

Every node/edge id is namespaced `{doc_id}:{bare_id}` before reaching
`GraphStore.load` -- the fix for the corpus-graph collision where every
document's `s0` collapsed into one node (retrieval-roadmap "Cross-store join
contract"). That id is the same `{doc_id}:s{i}` identity Milvus/RT-1 use for
sections, so a vector hit maps to its graph node with no translation. Every
node also carries a `doc_id` property, so `GraphStore.document_structure`/
`reading_order` can scope a read by exact match.

Version history: v2 (RT-5) namespaced ids; v3 moved the store to Postgres --
the bump makes every Report's old receipt a cache miss, so its next
`graph_load` (or `fdi-graph backfill`) really writes the new tables.
`GraphStore.load` replaces a Report's graph, so a re-run is harmless. A step
always loads (`reuses_result`): the receipt of an earlier, equal graph does not
say that no other was loaded since."""

from collections.abc import Callable, Mapping
from typing import cast

from fdi.modules.documents import REGISTRY, StageContext
from fdi.modules.retrieval.ports.graph import GraphStore


def _list_of_dicts(value: object) -> list[Mapping[str, object]]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _namespace_node(doc_id: str, node: Mapping[str, object]) -> dict[str, object]:
    return {
        "id": f"{doc_id}:{node.get('id')}",
        "type": node.get("type"),
        "label": node.get("label"),
        "doc_id": doc_id,
    }


def _namespace_edge(doc_id: str, edge: Mapping[str, object]) -> dict[str, object]:
    return {
        "source": f"{doc_id}:{edge.get('source')}",
        "target": f"{doc_id}:{edge.get('target')}",
        "type": edge.get("type"),
    }


class GraphLoadStage:
    name = "graph_load"
    version = 3
    deps: tuple[str, ...] = ("graph",)
    reuses_result = False

    async def run(self, ctx: StageContext) -> object:
        graph = cast(Mapping[str, object], await ctx.read("graph"))

        # Always wired since v3: the store lives in Postgres, which every
        # worker has (workers/composition.py). Missing means a composition bug,
        # and it says so instead of surfacing as a bare KeyError.
        raw = ctx.services.get("graph_store")
        if raw is None:
            raise RuntimeError("graph_load: no graph_store in the stage services")
        store = cast(GraphStore, raw)

        nodes: list[Mapping[str, object]] = [
            _namespace_node(ctx.doc_id, n) for n in _list_of_dicts(graph.get("nodes"))
        ]
        edges: list[Mapping[str, object]] = [
            _namespace_edge(ctx.doc_id, e) for e in _list_of_dicts(graph.get("edges"))
        ]

        # A worker that was overtaken must not put an older graph in place of a newer.
        if (still_ours := ctx.services.get("still_ours")) is not None:
            cast(Callable[[], None], still_ours)()
        receipt = await store.load(nodes, edges)
        return {
            "schema_version": 1,
            "loaded_nodes": receipt["loaded_nodes"],
            "loaded_edges": receipt["loaded_edges"],
        }


REGISTRY.register(GraphLoadStage())
