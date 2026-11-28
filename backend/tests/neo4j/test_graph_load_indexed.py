"""#59 against a real, throwaway Neo4j (testcontainers, the image compose
pins): the indexed, batched loader writes the same graph the old per-row
loader did; its writes plan as index seeks, not a cartesian product; and the
schema setup brings an old graph (no GraphNode label, perhaps duplicated
nodes) up to date without duplicating anything.

Never touches the developer's Neo4j: every test here wipes the database it
runs against, so it uses its own container and ignores FDI_NEO4J_URI. To
reuse an already-running throwaway Neo4j instead (testcontainers' log wait
can time out on a loaded box), point FDI_TEST_NEO4J_URI at it -- password
`fdi-test-password`, e.g. `docker run -d -p 17687:7687 -e
NEO4J_AUTH=neo4j/fdi-test-password neo4j:5.26.28` and
`FDI_TEST_NEO4J_URI=bolt://localhost:17687`. It WILL be wiped."""

from __future__ import annotations

import os
import sys
from collections.abc import Iterator
from typing import Any

import pytest

if sys.platform == "win32":
    os.environ.setdefault("TC_HOST", "localhost")

from fdi.platform import graphstore as gs
from neo4j import Driver, GraphDatabase, ManagedTransaction

pytestmark = [pytest.mark.neo4j, pytest.mark.integration]

NEO4J_IMAGE = "neo4j:5.26.28"  # docker/compose.yml pins the same
PASSWORD = "fdi-test-password"


@pytest.fixture(scope="module")
def neo4j_uri() -> Iterator[str]:
    throwaway = os.getenv("FDI_TEST_NEO4J_URI")
    if throwaway:
        yield throwaway
        return
    testcontainers_neo4j = pytest.importorskip("testcontainers.neo4j")
    from testcontainers.core.config import testcontainers_config

    # Neo4j's JVM can take longer than testcontainers' default 120 s to come
    # up on a loaded dev box; give it 5 minutes rather than flake.
    monkeypatch = pytest.MonkeyPatch()
    tries = max(testcontainers_config.max_tries, 300)
    monkeypatch.setattr(testcontainers_config, "max_tries", tries)
    try:
        with testcontainers_neo4j.Neo4jContainer(NEO4J_IMAGE, password=PASSWORD) as container:
            yield container.get_connection_url()
    finally:
        monkeypatch.undo()


@pytest.fixture
def driver(neo4j_uri: str) -> Iterator[Driver]:
    d = GraphDatabase.driver(neo4j_uri, auth=("neo4j", PASSWORD))
    _reset(d)
    yield d
    d.close()


@pytest.fixture
def store(neo4j_uri: str, driver: Driver) -> Iterator[gs.Neo4jGraphStore]:
    s = gs.Neo4jGraphStore(uri=neo4j_uri, user="neo4j", password=PASSWORD)
    yield s
    s.close()


def _reset(d: Driver) -> None:
    with d.session() as s:
        s.run("MATCH (n) DETACH DELETE n").consume()
        s.run(f"DROP CONSTRAINT {gs.ID_CONSTRAINT} IF EXISTS").consume()
        s.run(f"DROP INDEX {gs.ID_FALLBACK_INDEX} IF EXISTS").consume()


def _graph(doc_id: str) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    """A Report-shaped graph: every node type, both relationship types, an
    edge repeated, and an edge to a node this load does not carry."""
    def node(bare: str, type_: str, label: str) -> dict[str, object]:
        return {"id": f"{doc_id}:{bare}", "type": type_, "label": label, "doc_id": doc_id}

    def edge(a: str, b: str, type_: str) -> dict[str, object]:
        return {"source": f"{doc_id}:{a}", "target": f"{doc_id}:{b}", "type": type_}

    nodes = [node("doc", "document", "ACME annual report")]
    edges: list[dict[str, object]] = []
    for i in range(12):
        nodes.append(node(f"s{i}", "section", f"Section {i}"))
        edges.append(edge("doc", f"s{i}", "CONTAINS"))
        if i:
            edges.append(edge(f"s{i - 1}", f"s{i}", "READING_ORDER"))
        for j in range(4):
            nodes.append(node(f"s{i}p{j}", "paragraph", f"Paragraph {i}.{j}"))
            edges.append(edge(f"s{i}", f"s{i}p{j}", "CONTAINS"))
            if j:
                edges.append(edge(f"s{i}p{j - 1}", f"s{i}p{j}", "READING_ORDER"))
        nodes.append(node(f"t{i}", "table", f"Table {i}"))
        edges.append(edge(f"s{i}", f"t{i}", "CONTAINS"))
        if i % 3 == 0:
            nodes.append(node(f"f{i}", "figure", f"Figure {i}"))
            edges.append(edge(f"s{i}", f"f{i}", "CONTAINS"))
    edges.append(edge("doc", "s0", "CONTAINS"))  # a repeat: MERGE keeps one
    edges.append(edge("s11", "s12", "READING_ORDER"))  # s12 is not in this load
    return nodes, edges


def _legacy_load_tx(
    tx: ManagedTransaction, nodes: list[dict[str, object]], edges: list[dict[str, object]]
) -> None:
    """The loader as it was before #59, verbatim: one query per node and per
    edge, edge endpoints matched with no label."""
    for n in nodes:
        label = gs._cypher_label(n.get("type"))
        tx.run(
            f"MERGE (n:{label} {{id: $id}}) "
            "SET n.type = $type, n.label = $label, n.doc_id = $doc_id",
            id=n["id"], type=n["type"], label=n["label"], doc_id=n.get("doc_id"),
        )
    for e in edges:
        rel = gs._cypher_rel_type(e.get("type"))
        tx.run(
            f"MATCH (a {{id: $source}}), (b {{id: $target}}) "
            f"MERGE (a)-[r:{rel}]->(b) SET r.type = $type",
            source=e["source"], target=e["target"], type=e["type"],
        )


def _legacy_load(d: Driver, nodes: list[dict[str, object]], edges: list[dict[str, object]]
                 ) -> None:
    with d.session() as s:
        s.execute_write(_legacy_load_tx, nodes, edges)


def _snapshot(d: Driver) -> tuple[list[Any], list[Any]]:
    """Every node (its labels other than GraphNode, its properties) and every
    relationship (endpoints, type, properties), sorted."""
    with d.session() as s:
        nodes = sorted(
            (sorted(set(r["labels"]) - {gs.GRAPH_NODE_LABEL}), sorted(r["props"].items()))
            for r in s.run("MATCH (n) RETURN labels(n) AS labels, properties(n) AS props")
        )
        rels = sorted(
            (r["a"], r["type"], r["b"], sorted(r["props"].items()))
            for r in s.run(
                "MATCH (a)-[r]->(b) RETURN a.id AS a, type(r) AS type, b.id AS b, "
                "properties(r) AS props"
            )
        )
    return nodes, rels


def _operators(plan: dict[str, Any]) -> list[str]:
    ops = [str(plan["operatorType"]).split("@")[0]]
    for child in plan.get("children", []):
        ops.extend(_operators(child))
    return ops


def _scans_or_products(ops: list[str]) -> list[str]:
    return [
        op for op in ops
        if op.startswith(("CartesianProduct", "AllNodesScan", "NodeByLabelScan"))
    ]


def _explain(d: Driver, query: str, rows: list[dict[str, object]]) -> tuple[list[str], list[str]]:
    with d.session() as s:
        summary = s.run(f"EXPLAIN {query}", rows=rows).consume()
    assert summary.plan is not None
    notes = [f"{g.gql_status} {g.status_description}" for g in summary.gql_status_objects]
    return _operators(dict(summary.plan)), notes


def test_the_loaded_graph_is_the_one_the_old_loader_wrote(
    driver: Driver, store: gs.Neo4jGraphStore
) -> None:
    other_nodes, other_edges = _graph("other-report")
    nodes, edges = _graph("acme-2024")

    _legacy_load(driver, other_nodes, other_edges)
    _legacy_load(driver, nodes, edges)
    before = _snapshot(driver)

    _reset(driver)
    store.load(other_nodes, other_edges)
    receipt = store.load(nodes, edges)
    after = _snapshot(driver)

    assert receipt == {"loaded_nodes": len(nodes), "loaded_edges": len(edges)}
    assert len(after[0]) == len(before[0]) == 2 * len(nodes)
    assert len(after[1]) == len(before[1])
    assert after == before


def test_loading_a_report_twice_changes_nothing(
    driver: Driver, store: gs.Neo4jGraphStore
) -> None:
    nodes, edges = _graph("acme-2024")
    store.load(nodes, edges)
    once = _snapshot(driver)
    store.load(nodes, edges)
    assert _snapshot(driver) == once


def test_writes_plan_as_index_seeks_not_a_cartesian_product(
    driver: Driver, store: gs.Neo4jGraphStore
) -> None:
    nodes, edges = _graph("acme-2024")
    store.load(nodes, edges)  # sets up the schema, and gives the planner data

    edge_ops, edge_notes = _explain(driver, gs.edge_merge_query("CONTAINS"), edges[:3])
    assert sum("NodeUniqueIndexSeek" in op for op in edge_ops) == 2, edge_ops
    assert not _scans_or_products(edge_ops), edge_ops
    assert not any("Cartesian" in n for n in edge_notes), edge_notes

    node_ops, _ = _explain(driver, gs.node_merge_query("Section"), nodes[1:3])
    assert any("NodeUniqueIndexSeek" in op for op in node_ops), node_ops
    assert not _scans_or_products(node_ops), node_ops

    # The old edge query, for contrast: the test would catch a regression.
    legacy_ops, legacy_notes = _explain(
        driver, "MATCH (a {id: $rows}), (b {id: $rows}) RETURN a, b", []
    )
    assert "CartesianProduct" in legacy_ops, legacy_ops
    assert "AllNodesScan" in legacy_ops, legacy_ops


def test_an_old_graph_is_backfilled_not_duplicated(
    driver: Driver, store: gs.Neo4jGraphStore
) -> None:
    """A graph loaded before #59 has no GraphNode label. Reloading the same
    Report must find its nodes, not create a second copy of each."""
    nodes, edges = _graph("acme-2024")
    _legacy_load(driver, nodes, edges)
    before = _snapshot(driver)

    store.load(nodes, edges)

    assert _snapshot(driver) == before
    with driver.session() as s:
        unlabelled = s.run(
            f"MATCH (n) WHERE NOT n:{gs.GRAPH_NODE_LABEL} RETURN count(n) AS c"
        ).single()
    assert unlabelled is not None and unlabelled["c"] == 0
    assert store.ensure_schema() == gs.GraphSchemaStatus(
        unique=True, duplicate_doc_ids=(), labelled=0
    )


def test_duplicated_nodes_fall_back_to_a_plain_index_until_repaired(
    driver: Driver, store: gs.Neo4jGraphStore
) -> None:
    """Concurrent legacy loads of one Report (tcs-2024-25) left two nodes per
    id. The constraint cannot exist then; the id stays indexed, the Report is
    named, and once it is reloaded clean the constraint takes over."""
    clean_nodes, clean_edges = _graph("clean-report")
    nodes, edges = _graph("dup-report")
    _legacy_load(driver, clean_nodes, clean_edges)
    with driver.session() as s:
        for _ in range(2):  # two CREATEs: what racing MERGEs with no constraint do
            s.run(
                "UNWIND $rows AS row CREATE (n:Section {id: row.id}) "
                "SET n.type = row.type, n.label = row.label, n.doc_id = row.doc_id",
                rows=[n for n in nodes if n["type"] == "section"],
            ).consume()

    status = store.ensure_schema()
    assert status.unique is False
    assert status.duplicate_doc_ids == ("dup-report",)
    edge_ops, _ = _explain(driver, gs.edge_merge_query("CONTAINS"), edges[:3])
    assert sum(op.startswith("NodeIndexSeek") for op in edge_ops) == 2, edge_ops
    assert not _scans_or_products(edge_ops), edge_ops

    store.delete_document("dup-report")
    store.load(nodes, edges)  # what `fdi-graph repair` does per Report
    status = store.ensure_schema()
    assert status.unique is True
    with driver.session() as s:
        names = {r["name"] for r in s.run("SHOW INDEXES YIELD name")}
    assert gs.ID_FALLBACK_INDEX not in names
    assert gs.ID_CONSTRAINT in names  # the constraint's backing index
