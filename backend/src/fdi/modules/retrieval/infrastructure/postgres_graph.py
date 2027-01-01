"""PostgresGraphStore -- the GraphStore behind every structure-graph read and
load, backed by the `graph_node` / `graph_edge` tables (migration 0039,
ADR-0026). It replaced Neo4j: the graph is a strict two-level tree per Report
read only one hop at a time, which a pair of indexed tables serves without a
separate service.

Lives in retrieval's `infrastructure/` (does I/O): the `GraphStore` protocol
and `FakeGraphStore` live in `fdi.modules.retrieval.ports.graph`, and this
adapter satisfies that protocol structurally (rule 2: `infrastructure` sits
beside `ports`, below the services).

It owns an `async_sessionmaker` and opens one short transaction per call:
pipeline stages get no database session, and a read must not ride on a caller's
transaction it knows nothing about.

- `load` REPLACES a Report's graph in one transaction (delete, then bulk
  insert), so it is idempotent and a crash leaves the old graph or the new one,
  never a mix. Duplicate ids cannot exist: `graph_node.id` is the primary key.
  An edge whose endpoint is not among the loaded nodes is dropped, counted and
  logged (`graph.dangling_edges`) -- Neo4j's MATCH/MATCH/MERGE dropped such an
  edge silently.
- The reads are two index ranges per Report -- its nodes on `(doc_id, type)`
  and its edges on `(doc_id, type)` -- assembled with
  `fdi.modules.documents.domain.graph.order_reading_chain` and `numeric_id_sort_key`, the same
  ordering authority FakeGraphStore uses.
- Erasing a Report needs no call here: `document(id) ON DELETE CASCADE` removes
  its graph in the eraser's own transaction. `delete_document` remains for
  reloads and tools."""

from collections.abc import Iterable, Mapping, Sequence

import structlog
from sqlalchemy import delete, insert, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from fdi.modules.documents import RegistryRepository
from fdi.modules.documents.domain.graph import numeric_id_sort_key, order_reading_chain
from fdi.modules.retrieval.models import GraphEdgeRow, GraphNodeRow

log = structlog.get_logger(__name__)

# The closed vocabularies `build_graph` emits. The CHECK constraints enforce
# the same sets; checking here first fails with a clear message before
# anything is written, instead of an IntegrityError mid-transaction.
NODE_TYPES: frozenset[str] = frozenset({"document", "section", "paragraph", "table", "figure"})
EDGE_TYPES: frozenset[str] = frozenset({"CONTAINS", "READING_ORDER"})

_MEMBER_TYPES = ("paragraph", "table", "figure")


def _validate(nodes: Sequence[Mapping[str, object]], edges: Sequence[Mapping[str, object]]) -> None:
    """An unknown type means `build_graph`'s vocabulary changed without this
    module (and migration 0039's CHECKs) being updated: a code defect, not a
    runtime fact to degrade past."""
    for n in nodes:
        if n.get("type") not in NODE_TYPES:
            raise ValueError(f"unknown graph node type {n.get('type')!r} (node {n.get('id')!r})")
        if not isinstance(n.get("id"), str) or not isinstance(n.get("doc_id"), str):
            raise ValueError(f"graph node needs a str id and doc_id: {dict(n)!r}")
    for e in edges:
        if e.get("type") not in EDGE_TYPES:
            raise ValueError(f"unknown graph edge type {e.get('type')!r}")


class PostgresGraphStore:
    """GraphStore backed by Postgres (does I/O)."""

    def __init__(self, session_factory: "async_sessionmaker[AsyncSession]") -> None:
        self._sessions = session_factory

    async def load(
        self, nodes: list[Mapping[str, object]], edges: list[Mapping[str, object]]
    ) -> dict[str, object]:
        _validate(nodes, edges)
        doc_ids = {str(n["doc_id"]) for n in nodes}
        node_rows: dict[str, dict[str, object]] = {}
        for n in nodes:
            node_rows.setdefault(str(n["id"]), {
                "id": n["id"], "doc_id": n["doc_id"], "type": n["type"], "label": n.get("label"),
            })
        edge_rows: dict[tuple[str, str, str], dict[str, object]] = {}
        dangling = 0
        for e in edges:
            source, target, rel = e.get("source"), e.get("target"), str(e.get("type"))
            if not (isinstance(source, str) and source in node_rows
                    and isinstance(target, str) and target in node_rows):
                dangling += 1
                continue
            edge_rows.setdefault((source, target, rel), {
                "source_id": source, "target_id": target, "type": rel,
                "doc_id": node_rows[source]["doc_id"],
            })

        async with self._sessions() as session, session.begin():
            # Before the first row: a deletion of the Report locks it first and its graph after.
            for doc_id in sorted(doc_ids):
                await RegistryRepository(session).hold_document(doc_id)
            if doc_ids:
                await self._delete(session, doc_ids)
            if node_rows:
                await session.execute(insert(GraphNodeRow), list(node_rows.values()))
            if edge_rows:
                await session.execute(insert(GraphEdgeRow), list(edge_rows.values()))
        if dangling:
            log.warning("graph.dangling_edges", doc_ids=sorted(doc_ids), dropped=dangling)
        return {"loaded_nodes": len(node_rows), "loaded_edges": len(edge_rows)}

    @staticmethod
    async def _delete(session: AsyncSession, doc_ids: Iterable[str]) -> None:
        ids = list(doc_ids)
        # Edges first, by their own doc_id index: cheaper than letting the node
        # delete cascade into them one endpoint lookup at a time.
        await session.execute(delete(GraphEdgeRow).where(GraphEdgeRow.doc_id.in_(ids)))
        await session.execute(delete(GraphNodeRow).where(GraphNodeRow.doc_id.in_(ids)))

    async def neighbors(self, node_id: str) -> list[dict[str, object]]:
        columns = (GraphEdgeRow.type, GraphNodeRow.id, GraphNodeRow.type,
                   GraphNodeRow.label, GraphNodeRow.doc_id)
        out_q = (select(*columns).join(GraphNodeRow, GraphNodeRow.id == GraphEdgeRow.target_id)
                 .where(GraphEdgeRow.source_id == node_id))
        in_q = (select(*columns).join(GraphNodeRow, GraphNodeRow.id == GraphEdgeRow.source_id)
                .where(GraphEdgeRow.target_id == node_id))
        async with self._sessions() as session:
            outs = (await session.execute(out_q)).tuples().all()
            ins = (await session.execute(in_q)).tuples().all()
        result: list[dict[str, object]] = []
        for direction, rows in (("out", outs), ("in", ins)):
            for rel, nid, ntype, label, doc_id in sorted(rows, key=lambda r: (r[0], r[1])):
                result.append({
                    "node": {"id": nid, "type": ntype, "label": label, "doc_id": doc_id},
                    "relationship": rel,
                    "direction": direction,
                })
        return result

    async def _graph(
        self, doc_id: str, node_types: Sequence[str], edge_types: Sequence[str]
    ) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
        async with self._sessions() as session:
            node_rows = (await session.execute(
                select(GraphNodeRow.id, GraphNodeRow.type, GraphNodeRow.label, GraphNodeRow.doc_id)
                .where(GraphNodeRow.doc_id == doc_id, GraphNodeRow.type.in_(node_types))
            )).tuples().all()
            edge_rows = (await session.execute(
                select(GraphEdgeRow.source_id, GraphEdgeRow.target_id, GraphEdgeRow.type)
                .where(GraphEdgeRow.doc_id == doc_id, GraphEdgeRow.type.in_(edge_types))
            )).tuples().all()
        nodes: list[dict[str, object]] = [
            {"id": nid, "type": ntype, "label": label, "doc_id": did}
            for nid, ntype, label, did in node_rows
        ]
        edges: list[dict[str, object]] = [
            {"source": s, "target": t, "type": rel} for s, t, rel in edge_rows
        ]
        return nodes, edges

    async def document_structure(self, doc_id: str) -> dict[str, object]:
        nodes, edges = await self._graph(
            doc_id, ("document", "section", *_MEMBER_TYPES), ("CONTAINS", "READING_ORDER")
        )
        by_type: dict[str, list[dict[str, object]]] = {}
        for n in nodes:
            by_type.setdefault(str(n["type"]), []).append(n)
        documents = sorted(by_type.get("document", []), key=lambda n: str(n["id"]))
        document = documents[0] if documents else None

        reading = [e for e in edges if e["type"] == "READING_ORDER"]
        sections = order_reading_chain(by_type.get("section", []), reading)

        member_by_id = {str(n["id"]): n for t in _MEMBER_TYPES for n in by_type.get(t, [])}
        members: dict[str, dict[str, list[dict[str, object]]]] = {}
        for e in edges:
            if e["type"] != "CONTAINS":
                continue
            child = member_by_id.get(str(e["target"]))
            if child is None:
                continue
            members.setdefault(str(e["source"]), {}).setdefault(
                str(child["type"]), []
            ).append(dict(child))

        views: list[dict[str, object]] = []
        for s in sections:
            owned = members.get(str(s["id"]), {})
            views.append({
                **s,
                "paragraphs": order_reading_chain(owned.get("paragraph", []), reading),
                "tables": sorted(owned.get("table", []),
                                 key=lambda n: numeric_id_sort_key(doc_id, n.get("id"))),
                "figures": sorted(owned.get("figure", []),
                                  key=lambda n: numeric_id_sort_key(doc_id, n.get("id"))),
            })
        return {"document": document, "sections": views}

    async def reading_order(self, doc_id: str) -> list[dict[str, object]]:
        sections, edges = await self._graph(doc_id, ("section",), ("READING_ORDER",))
        return order_reading_chain(sections, edges)

    async def delete_document(self, doc_id: str) -> None:
        async with self._sessions() as session, session.begin():
            await self._delete(session, [doc_id])
