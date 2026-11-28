"""Neo4jGraphStore's write path against a monkeypatched fake driver -- no
live Neo4j. The live proofs (the same graph as the old loader, index seeks in
the plan) are in tests/neo4j/test_graph_load_indexed.py."""

import pytest

from tests.conftest import TEST_SIGNING_SECRET


class _Result:
    def __init__(self, rows: list[dict[str, object]] | None = None) -> None:
        self._rows = rows or []

    def consume(self) -> None:
        return None

    def single(self) -> dict[str, object] | None:
        return self._rows[0] if self._rows else None

    def __iter__(self):  # type: ignore[no-untyped-def]
        return iter(self._rows)


class _Recorder:
    """Every query the store sends: `writes` inside execute_write, `auto` as
    auto-commit `session.run` (schema setup and the label backfill)."""

    def __init__(self, *, constraint_exists: bool = True) -> None:
        self.writes: list[tuple[str, dict[str, object]]] = []
        self.auto: list[str] = []
        self.constraint_exists = constraint_exists


def _store(
    monkeypatch: pytest.MonkeyPatch, rec: _Recorder, calls: dict[str, object] | None = None
):  # type: ignore[no-untyped-def]
    from fdi.platform import graphstore as gs

    class _FakeTx:
        def run(self, query: str, **kwargs: object) -> _Result:
            rec.writes.append((query, kwargs))
            return _Result()

    class _FakeSession:
        def __enter__(self) -> "_FakeSession":
            return self

        def __exit__(self, *exc: object) -> None:
            return None

        def run(self, query: str, **kwargs: object) -> _Result:
            rec.auto.append(query)
            if query.startswith("SHOW CONSTRAINTS"):
                return _Result([{"n": 1 if rec.constraint_exists else 0}])
            return _Result()

        def execute_write(self, fn, *args: object) -> object:  # type: ignore[no-untyped-def]
            return fn(_FakeTx(), *args)

    class _FakeDriver:
        def session(self) -> _FakeSession:
            return _FakeSession()

    class _FakeGraphDatabase:
        @staticmethod
        def driver(uri: str, auth: tuple[str, str]) -> _FakeDriver:
            if calls is not None:
                calls["uri"], calls["auth"] = uri, auth
            return _FakeDriver()

    monkeypatch.setattr(gs, "GraphDatabase", _FakeGraphDatabase)
    return gs.Neo4jGraphStore(uri="bolt://h:7687", user="neo4j", password="pw")


def test_neo4j_store_loads_nodes_and_edges_in_unwind_batches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#59: one UNWIND per label and per relationship type, not one `tx.run`
    per node and per edge."""
    rec, calls = _Recorder(), {}
    store = _store(monkeypatch, rec, calls)
    assert calls == {"uri": "bolt://h:7687", "auth": ("neo4j", "pw")}

    nodes = [
        {"id": "d1:doc", "type": "document", "label": "ACME", "doc_id": "d1"},
        {"id": "d1:s0", "type": "section", "label": "S0", "doc_id": "d1"},
        {"id": "d1:s1", "type": "section", "label": "S1", "doc_id": "d1"},
    ]
    edges = [
        {"source": "d1:doc", "target": "d1:s0", "type": "CONTAINS"},
        {"source": "d1:doc", "target": "d1:s1", "type": "CONTAINS"},
        {"source": "d1:s0", "target": "d1:s1", "type": "READING_ORDER"},
    ]
    assert store.load(nodes, edges) == {"loaded_nodes": 3, "loaded_edges": 3}

    assert len(rec.writes) == 4
    node_writes = {
        label: kw
        for q, kw in rec.writes
        for label in ("Document", "Section")
        if f"MERGE (n:GraphNode:{label} " in q
    }
    assert node_writes == {
        "Document": {"rows": [
            {"id": "d1:doc", "type": "document", "label": "ACME", "doc_id": "d1"}]},
        "Section": {"rows": [
            {"id": "d1:s0", "type": "section", "label": "S0", "doc_id": "d1"},
            {"id": "d1:s1", "type": "section", "label": "S1", "doc_id": "d1"}]},
    }
    contains = [kw for q, kw in rec.writes if "MERGE (a)-[r:CONTAINS]->(b)" in q]
    reading = [kw for q, kw in rec.writes if "MERGE (a)-[r:READING_ORDER]->(b)" in q]
    assert contains == [{"rows": [
        {"source": "d1:doc", "target": "d1:s0", "type": "CONTAINS"},
        {"source": "d1:doc", "target": "d1:s1", "type": "CONTAINS"}]}]
    assert reading == [
        {"rows": [{"source": "d1:s0", "target": "d1:s1", "type": "READING_ORDER"}]}
    ]
    # every node write precedes every edge write
    kinds = ["node" if "MERGE (n:" in q else "edge" for q, _ in rec.writes]
    assert kinds == ["node", "node", "edge", "edge"]


def test_edge_endpoints_are_matched_through_the_indexed_shared_label(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The old `MATCH (a {id: $source}), (b {id: $target})` had no label, so
    Neo4j scanned every node for every edge (a cartesian product)."""
    rec = _Recorder()
    store = _store(monkeypatch, rec)
    store.load(
        [{"id": "d1:s0", "type": "section", "label": "S", "doc_id": "d1"}],
        [{"source": "d1:s0", "target": "d1:s0p0", "type": "CONTAINS"}],
    )
    (edge_query,) = [q for q, _ in rec.writes if "-[r:" in q]
    assert "UNWIND $rows AS row" in edge_query
    assert "MATCH (a:GraphNode {id: row.source})" in edge_query
    assert "MATCH (b:GraphNode {id: row.target})" in edge_query
    assert "MATCH (a {" not in edge_query
    assert "), (b" not in edge_query, "two patterns in one MATCH is the cartesian shape"


def test_large_loads_are_split_into_bounded_batches(monkeypatch: pytest.MonkeyPatch) -> None:
    from fdi.platform import graphstore as gs

    rec = _Recorder()
    store = _store(monkeypatch, rec)
    n = gs.LOAD_BATCH_SIZE * 2 + 1
    nodes = [
        {"id": f"d1:s{i}", "type": "section", "label": "S", "doc_id": "d1"} for i in range(n)
    ]
    store.load(nodes, [])
    sizes = [len(kw["rows"]) for _, kw in rec.writes]  # type: ignore[arg-type]
    assert sizes == [gs.LOAD_BATCH_SIZE, gs.LOAD_BATCH_SIZE, 1]


def test_neo4j_store_uses_every_known_label_and_rel_type(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rec = _Recorder()
    store = _store(monkeypatch, rec)
    nodes = [
        {"id": f"d1:{t}", "type": t, "label": t, "doc_id": "d1"}
        for t in ("document", "section", "paragraph", "table", "figure")
    ]
    store.load(nodes, [
        {"source": "d1:section", "target": "d1:table", "type": "CONTAINS"},
        {"source": "d1:section", "target": "d1:paragraph", "type": "READING_ORDER"},
    ])
    queries = [q for q, _ in rec.writes]
    for label in ("Document", "Section", "Paragraph", "Table", "Figure"):
        assert any(f"MERGE (n:GraphNode:{label} " in q for q in queries), label
    assert any("MERGE (a)-[r:CONTAINS]->(b)" in q for q in queries)
    assert any("MERGE (a)-[r:READING_ORDER]->(b)" in q for q in queries)
    assert not any("MERGE (n:Node" in q or ":REL" in q for q in queries)


def test_neo4j_store_unknown_node_type_raises_before_writing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rec = _Recorder()
    store = _store(monkeypatch, rec)
    with pytest.raises(ValueError, match="unknown graph node type"):
        store.load([
            {"id": "d1:s0", "type": "section", "label": "S", "doc_id": "d1"},
            {"id": "x", "type": "widget", "label": "?", "doc_id": "d1"},
        ], [])
    assert rec.writes == []


def test_neo4j_store_unknown_edge_type_raises_before_writing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rec = _Recorder()
    store = _store(monkeypatch, rec)
    with pytest.raises(ValueError, match="unknown graph edge type"):
        store.load(
            [{"id": "d1:s0", "type": "section", "label": "S", "doc_id": "d1"}],
            [{"source": "d1:s0", "target": "d1:s1", "type": "LINKS"}],
        )
    assert rec.writes == []


def test_the_first_load_sets_up_the_schema_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """Existing graphs predate the GraphNode label: the first load on a store
    backfills it onto every known-label node before writing, or MERGE on
    GraphNode would create a second copy of each old node."""
    rec = _Recorder()
    store = _store(monkeypatch, rec)
    node = [{"id": "d1:s0", "type": "section", "label": "S", "doc_id": "d1"}]
    store.load(node, [])
    first = list(rec.auto)
    for label in ("Document", "Section", "Paragraph", "Table", "Figure"):
        assert any(f"MATCH (n:{label})" in q and "SET n:GraphNode" in q for q in first), label
    store.load(node, [])
    assert rec.auto == first, "schema setup runs once per store, not once per load"


def test_from_settings_none_when_unconfigured() -> None:
    from fdi.platform.config import Settings
    from fdi.platform.graphstore import Neo4jGraphStore

    s = Settings(
        database_url="postgresql+asyncpg://u:p@h:5432/db",
        broker_url="amqp://guest:guest@h:5672/%2F", result_backend="redis://h:6379/0",
        s3_endpoint="h:9000", s3_access_key="ak", s3_secret_key="sk",
        auth_secret=TEST_SIGNING_SECRET,
    )
    assert Neo4jGraphStore.from_settings(s) is None
