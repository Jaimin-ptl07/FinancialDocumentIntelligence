"""Neo4jGraphStore -- GraphStore backed by a real Neo4j instance via the
official `neo4j` driver.

Lives in `platform` (does I/O), not `pipeline`: the `GraphStore` protocol and
`FakeGraphStore` live in `fdi.pipeline.graphstore`. This module structurally
satisfies that protocol without importing it -- `platform` may not import
`pipeline` per the layered architecture contract.

`GraphDatabase` is imported at module level (rather than inside `__init__`) so
tests can monkeypatch `fdi.platform.graphstore.GraphDatabase` with a fake --
no live Neo4j call in the suite.

Writes are indexed and batched (#59). Every node also carries the shared label
`GraphNode`, whose `id` is unique (constraint `graph_node_id`), and `load`
sends one `UNWIND` per label and per relationship type: nodes MERGE on
`(:GraphNode:<Label> {id})` and edge endpoints MATCH on `(:GraphNode {id})`,
each an index seek. The edge write used to be `MATCH (a {id: $source}),
(b {id: $target})` -- no label, so every edge scanned every node in the
database, and graph_load grew slower with every Report already loaded.

Graphs loaded before the label existed are brought up to date by
`ensure_schema`, which the first `load` on each store runs before writing:
it backfills `GraphNode` onto every Document/Section/Paragraph/Table/Figure
node lacking it (else MERGE on GraphNode would create a second copy of each)
and then creates the constraint. If nodes already share an id -- concurrent
loads of one document, before #59 serialised them, did that -- the constraint
cannot exist yet; a plain index on the same property takes its place, so
loads still seek, and the affected documents are reported (`fdi-graph setup`;
`fdi-graph repair` reloads them, after which the constraint is created)."""

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass

import structlog
from neo4j.exceptions import ClientError

from fdi.core.graph import numeric_id_sort_key, order_reading_chain
from fdi.platform.config import Settings
from neo4j import Driver, GraphDatabase, ManagedTransaction, Session

log = structlog.get_logger(__name__)

_NODE_LABELS: Mapping[str, str] = {
    "document": "Document", "section": "Section", "paragraph": "Paragraph",
    "table": "Table", "figure": "Figure",
}
_EDGE_REL_TYPES: Mapping[str, str] = {"CONTAINS": "CONTAINS", "READING_ORDER": "READING_ORDER"}


def _cypher_label(node_type: object) -> str:
    """The real Cypher label for a graph node `type`, from a closed allowlist.

    Cypher does not allow a parameterized label ($type in a label position is
    a syntax error), so the label MUST be built into the query text -- doing
    that from an unvalidated `type` would let a malformed artifact inject
    arbitrary Cypher via the label position. Only this function's RETURN
    VALUE (one of the dict's fixed literals, never `node_type` itself) may
    ever reach an f-string. An unknown type raises rather than falling back
    to a generic label: it means `build_graph`'s type vocabulary changed
    without this module being updated, not a runtime fact to degrade past.
    """
    if not isinstance(node_type, str) or node_type not in _NODE_LABELS:
        raise ValueError(f"unknown graph node type: {node_type!r}; known: {sorted(_NODE_LABELS)}")
    return _NODE_LABELS[node_type]


def _cypher_rel_type(edge_type: object) -> str:
    """The real Cypher relationship type for a graph edge `type`. Same
    injection-safety and fail-loud rationale as `_cypher_label`."""
    if not isinstance(edge_type, str) or edge_type not in _EDGE_REL_TYPES:
        raise ValueError(
            f"unknown graph edge type: {edge_type!r}; known: {sorted(_EDGE_REL_TYPES)}"
        )
    return _EDGE_REL_TYPES[edge_type]


GRAPH_NODE_LABEL = "GraphNode"
ID_CONSTRAINT = "graph_node_id"
ID_FALLBACK_INDEX = "graph_node_id_index"
# Rows per UNWIND. Bounds one query's parameter payload; every batch of a load
# still runs in the same transaction, so a load is all-or-nothing as before.
LOAD_BATCH_SIZE = 2000
BACKFILL_BATCH_SIZE = 10000


def node_merge_query(label: str) -> str:
    """The batched node write for one label (a value of `_cypher_label`)."""
    return (
        f"UNWIND $rows AS row MERGE (n:{GRAPH_NODE_LABEL}:{label} {{id: row.id}}) "
        "SET n.type = row.type, n.label = row.label, n.doc_id = row.doc_id"
    )


def edge_merge_query(rel: str) -> str:
    """The batched edge write for one relationship type (a value of
    `_cypher_rel_type`). Each endpoint is an index seek on GraphNode.id -- the
    old single MATCH of two unlabeled patterns planned as a cartesian product
    of two all-node scans. The target is sought inside a per-row subquery:
    two adjacent independent MATCH clauses (even split by a WITH) are still
    joined with a CartesianProduct operator -- of two one-row seeks, cheap,
    but the shape this issue set out to remove. Measured on Neo4j 5.26."""
    return (
        "UNWIND $rows AS row "
        f"MATCH (a:{GRAPH_NODE_LABEL} {{id: row.source}}) "
        "CALL (row, a) { "
        f"MATCH (b:{GRAPH_NODE_LABEL} {{id: row.target}}) "
        f"MERGE (a)-[r:{rel}]->(b) SET r.type = row.type "
        "}"
    )


@dataclass(frozen=True)
class GraphSchemaStatus:
    """What `ensure_schema` found and did."""

    unique: bool  # graph_node_id exists: GraphNode.id is enforced unique
    duplicate_doc_ids: tuple[str | None, ...]  # documents whose nodes share an id
    labelled: int  # nodes the backfill gave the GraphNode label this time


def _batches(rows: Sequence[dict[str, object]]) -> Iterator[list[dict[str, object]]]:
    for start in range(0, len(rows), LOAD_BATCH_SIZE):
        yield list(rows[start:start + LOAD_BATCH_SIZE])


class Neo4jGraphStore:
    """GraphStore backed by Neo4j. Lives in platform (does I/O)."""

    def __init__(self, *, uri: str, user: str, password: str) -> None:
        self._driver: Driver = GraphDatabase.driver(uri, auth=(user, password))
        self._schema_ready = False

    def load(
        self, nodes: list[Mapping[str, object]], edges: list[Mapping[str, object]]
    ) -> dict[str, object]:
        node_rows, edge_rows = self._grouped_rows(nodes, edges)
        if not self._schema_ready:
            self.ensure_schema()
            self._schema_ready = True
        with self._driver.session() as session:
            session.execute_write(self._load_tx, node_rows, edge_rows)
        return {"loaded_nodes": len(nodes), "loaded_edges": len(edges)}

    @staticmethod
    def _grouped_rows(
        nodes: list[Mapping[str, object]], edges: list[Mapping[str, object]]
    ) -> tuple[dict[str, list[dict[str, object]]], dict[str, list[dict[str, object]]]]:
        """Rows per label and per relationship type, in input order. Every
        type is validated here, before anything is written."""
        node_rows: dict[str, list[dict[str, object]]] = {}
        for node in nodes:
            node_rows.setdefault(_cypher_label(node.get("type")), []).append({
                "id": node["id"], "type": node["type"], "label": node["label"],
                "doc_id": node.get("doc_id"),
            })
        edge_rows: dict[str, list[dict[str, object]]] = {}
        for edge in edges:
            edge_rows.setdefault(_cypher_rel_type(edge.get("type")), []).append({
                "source": edge["source"], "target": edge["target"], "type": edge["type"],
            })
        return node_rows, edge_rows

    @staticmethod
    def _load_tx(
        tx: ManagedTransaction,
        node_rows: Mapping[str, list[dict[str, object]]],
        edge_rows: Mapping[str, list[dict[str, object]]],
    ) -> None:
        for label, rows in node_rows.items():
            for batch in _batches(rows):
                tx.run(node_merge_query(label), rows=batch).consume()
        for rel, rows in edge_rows.items():
            for batch in _batches(rows):
                tx.run(edge_merge_query(rel), rows=batch).consume()

    def ensure_schema(self) -> GraphSchemaStatus:
        """Idempotent: backfill the GraphNode label, then make GraphNode.id
        indexed -- unique when no two nodes share an id, a plain index (and the
        offending documents reported) when some do. See the module docstring.

        A failed backfill raises: loading on top of unlabelled nodes would
        duplicate them. A failed index step only logs -- two workers creating
        the same index at once, say -- since loads stay correct without it."""
        with self._driver.session() as session:
            labelled = self._backfill_label(session)
            try:
                return self._ensure_id_index(session, labelled)
            except ClientError as exc:
                log.warning("graph.schema_index_failed", error=repr(exc))
                return GraphSchemaStatus(unique=False, duplicate_doc_ids=(), labelled=labelled)

    @staticmethod
    def _backfill_label(session: Session) -> int:
        labelled = 0
        for label in _NODE_LABELS.values():
            summary = session.run(
                f"MATCH (n:{label}) WHERE NOT n:{GRAPH_NODE_LABEL} "
                f"CALL (n) {{ SET n:{GRAPH_NODE_LABEL} }} "
                f"IN TRANSACTIONS OF {BACKFILL_BATCH_SIZE} ROWS"
            ).consume()
            labelled += summary.counters.labels_added if summary is not None else 0
        if labelled:
            log.info("graph.label_backfilled", label=GRAPH_NODE_LABEL, nodes=labelled)
        return labelled

    @staticmethod
    def _ensure_id_index(session: Session, labelled: int) -> GraphSchemaStatus:
        exists = session.run(
            "SHOW CONSTRAINTS YIELD name WHERE name = $name RETURN count(*) AS n",
            name=ID_CONSTRAINT,
        ).single()
        if exists is not None and exists["n"]:
            return GraphSchemaStatus(unique=True, duplicate_doc_ids=(), labelled=labelled)
        duplicates = tuple(
            r["doc_id"] for r in session.run(
                f"MATCH (n:{GRAPH_NODE_LABEL}) WITH n.id AS id, count(*) AS c, "
                "collect(DISTINCT n.doc_id) AS docs WHERE c > 1 "
                "UNWIND docs AS doc_id RETURN DISTINCT doc_id ORDER BY doc_id"
            )
        )
        if duplicates:
            session.run(
                f"CREATE INDEX {ID_FALLBACK_INDEX} IF NOT EXISTS "
                f"FOR (n:{GRAPH_NODE_LABEL}) ON (n.id)"
            ).consume()
            log.warning(
                "graph.duplicate_node_ids", doc_ids=list(duplicates), remedy="fdi-graph repair"
            )
            return GraphSchemaStatus(unique=False, duplicate_doc_ids=duplicates, labelled=labelled)
        # A constraint cannot coexist with a plain index on the same property.
        session.run(f"DROP INDEX {ID_FALLBACK_INDEX} IF EXISTS").consume()
        session.run(
            f"CREATE CONSTRAINT {ID_CONSTRAINT} IF NOT EXISTS "
            f"FOR (n:{GRAPH_NODE_LABEL}) REQUIRE n.id IS UNIQUE"
        ).consume()
        return GraphSchemaStatus(unique=True, duplicate_doc_ids=(), labelled=labelled)

    def neighbors(self, node_id: str) -> list[dict[str, object]]:
        with self._driver.session() as session:
            return session.execute_read(self._neighbors_tx, node_id)

    @staticmethod
    def _neighbors_tx(tx: ManagedTransaction, node_id: str) -> list[dict[str, object]]:
        rows = tx.run(
            "MATCH (n {id: $id})-[r]->(m) "
            "RETURN type(r) AS relationship, 'out' AS direction, "
            "m.id AS id, m.type AS type, m.label AS label, m.doc_id AS doc_id "
            "UNION "
            "MATCH (n {id: $id})<-[r]-(m) "
            "RETURN type(r) AS relationship, 'in' AS direction, "
            "m.id AS id, m.type AS type, m.label AS label, m.doc_id AS doc_id",
            id=node_id,
        )
        return [
            {
                "node": {
                    "id": r["id"], "type": r["type"], "label": r["label"], "doc_id": r["doc_id"],
                },
                "relationship": r["relationship"],
                "direction": r["direction"],
            }
            for r in rows
        ]

    def document_structure(self, doc_id: str) -> dict[str, object]:
        with self._driver.session() as session:
            return session.execute_read(self._document_structure_tx, doc_id)

    @staticmethod
    def _sections_in_reading_order(tx: ManagedTransaction, doc_id: str) -> list[dict[str, object]]:
        sections = [
            {"id": r["id"], "type": "section", "label": r["label"], "doc_id": doc_id}
            for r in tx.run(
                "MATCH (s:Section {doc_id: $doc_id}) RETURN s.id AS id, s.label AS label",
                doc_id=doc_id,
            )
        ]
        edges = [
            {"source": r["source"], "target": r["target"], "type": "READING_ORDER"}
            for r in tx.run(
                "MATCH (a:Section {doc_id: $doc_id})-[:READING_ORDER]->"
                "(b:Section {doc_id: $doc_id}) RETURN a.id AS source, b.id AS target",
                doc_id=doc_id,
            )
        ]
        return order_reading_chain(sections, edges)

    @staticmethod
    def _document_structure_tx(tx: ManagedTransaction, doc_id: str) -> dict[str, object]:
        doc_row = tx.run(
            "MATCH (d:Document {doc_id: $doc_id}) RETURN d.id AS id, d.label AS label",
            doc_id=doc_id,
        ).single()
        document = (
            {"id": doc_row["id"], "type": "document", "label": doc_row["label"], "doc_id": doc_id}
            if doc_row is not None
            else None
        )
        ordered_sections = Neo4jGraphStore._sections_in_reading_order(tx, doc_id)

        paragraphs = [
            {"id": r["id"], "type": "paragraph", "label": r["label"], "section_id": r["section_id"]}
            for r in tx.run(
                "MATCH (s:Section {doc_id: $doc_id})-[:CONTAINS]->(p:Paragraph {doc_id: $doc_id}) "
                "RETURN p.id AS id, p.label AS label, s.id AS section_id",
                doc_id=doc_id,
            )
        ]
        para_edges = [
            {"source": r["source"], "target": r["target"], "type": "READING_ORDER"}
            for r in tx.run(
                "MATCH (a:Paragraph {doc_id: $doc_id})-[:READING_ORDER]->"
                "(b:Paragraph {doc_id: $doc_id}) RETURN a.id AS source, b.id AS target",
                doc_id=doc_id,
            )
        ]
        by_section: dict[str, list[dict[str, object]]] = {}
        for p in paragraphs:
            by_section.setdefault(str(p["section_id"]), []).append(
                {"id": p["id"], "type": p["type"], "label": p["label"], "doc_id": doc_id}
            )

        tables_by_section = Neo4jGraphStore._grouped_members(tx, doc_id, "Table", "table")
        figures_by_section = Neo4jGraphStore._grouped_members(tx, doc_id, "Figure", "figure")

        sections = [
            {
                **s,
                "paragraphs": order_reading_chain(by_section.get(str(s["id"]), []), para_edges),
                "tables": tables_by_section.get(str(s["id"]), []),
                "figures": figures_by_section.get(str(s["id"]), []),
            }
            for s in ordered_sections
        ]
        return {"document": document, "sections": sections}

    @staticmethod
    def _grouped_members(
        tx: ManagedTransaction, doc_id: str, label: str, node_type: str
    ) -> dict[str, list[dict[str, object]]]:
        """Every `label`-typed node CONTAINS-linked to a Section, grouped by
        owning section id, each list numeric-suffix-sorted (NOT lexicographic
        -- see `numeric_id_sort_key`). Same query shape as the existing
        `paragraphs` one; no READING_ORDER chain exists for these types."""
        rows = [
            {"id": r["id"], "label": r["label"], "section_id": r["section_id"]}
            for r in tx.run(
                f"MATCH (s:Section {{doc_id: $doc_id}})-[:CONTAINS]->"
                f"(n:{label} {{doc_id: $doc_id}}) "
                "RETURN n.id AS id, n.label AS label, s.id AS section_id",
                doc_id=doc_id,
            )
        ]
        by_section: dict[str, list[dict[str, object]]] = {}
        for r in rows:
            by_section.setdefault(str(r["section_id"]), []).append(
                {"id": r["id"], "type": node_type, "label": r["label"], "doc_id": doc_id}
            )
        for members in by_section.values():
            members.sort(key=lambda n: numeric_id_sort_key(doc_id, n.get("id")))
        return by_section

    def reading_order(self, doc_id: str) -> list[dict[str, object]]:
        with self._driver.session() as session:
            return session.execute_read(self._sections_in_reading_order, doc_id)

    def delete_document(self, doc_id: str) -> None:
        with self._driver.session() as session:
            session.execute_write(self._delete_document_tx, doc_id)

    @staticmethod
    def _delete_document_tx(tx: ManagedTransaction, doc_id: str) -> None:
        tx.run("MATCH (n {doc_id: $doc_id}) DETACH DELETE n", doc_id=doc_id)

    def close(self) -> None:
        self._driver.close()

    @staticmethod
    def from_settings(settings: "Settings") -> "Neo4jGraphStore | None":
        if not settings.neo4j_uri or not settings.neo4j_password:
            return None
        return Neo4jGraphStore(
            uri=settings.neo4j_uri,
            user=settings.neo4j_user,
            password=settings.neo4j_password,
        )
