from fdi.modules.retrieval.ports.graph import FakeGraphStore, GraphStore


async def test_fake_records_calls_and_drops_a_dangling_edge() -> None:
    """`load` keeps an edge only when both endpoints are among the nodes, and
    counts what it kept -- the contract PostgresGraphStore implements too."""
    fake = FakeGraphStore()
    store: GraphStore = fake
    nodes = [{"id": "d1:doc", "type": "document", "label": "ACME", "doc_id": "d1"}]
    edges = [{"source": "d1:doc", "target": "d1:s0", "type": "CONTAINS"}]  # no s0 node
    receipt = await store.load(nodes, edges)
    assert receipt == {"loaded_nodes": 1, "loaded_edges": 0}
    assert fake.calls == 1
    assert fake.loaded_nodes == nodes
    assert fake.loaded_edges == []


async def test_fake_load_replaces_one_report_and_keeps_the_others() -> None:
    fake = FakeGraphStore()
    a = {"id": "d1:a", "type": "section", "label": "A", "doc_id": "d1"}
    b = {"id": "d1:b", "type": "section", "label": "B", "doc_id": "d1"}
    other = {"id": "d2:a", "type": "section", "label": "A", "doc_id": "d2"}
    await fake.load([a, b], [{"source": "d1:a", "target": "d1:b", "type": "READING_ORDER"}])
    await fake.load([other], [])
    await fake.load([a], [])  # d1 reloaded with one node: b and its edge are gone
    assert fake.calls == 3
    assert sorted(str(n["id"]) for n in fake.loaded_nodes) == ["d1:a", "d2:a"]
    assert fake.loaded_edges == []


async def test_fake_load_is_idempotent() -> None:
    fake = FakeGraphStore()
    nodes = [{"id": "d1:a", "type": "section", "label": "A", "doc_id": "d1"},
             {"id": "d1:a", "type": "section", "label": "dup", "doc_id": "d1"}]
    edges = [{"source": "d1:a", "target": "d1:a", "type": "READING_ORDER"}] * 2
    first = await fake.load(nodes, edges)
    second = await fake.load(nodes, edges)
    assert first == second == {"loaded_nodes": 1, "loaded_edges": 1}
    assert len(fake.loaded_nodes) == 1 and len(fake.loaded_edges) == 1


async def _load_two_section_doc(fake: FakeGraphStore, doc_id: str) -> None:
    nodes = [
        {"id": f"{doc_id}:doc", "type": "document", "label": "ACME", "doc_id": doc_id},
        {"id": f"{doc_id}:s0", "type": "section", "label": "First", "doc_id": doc_id},
        {"id": f"{doc_id}:s1", "type": "section", "label": "Second", "doc_id": doc_id},
        {"id": f"{doc_id}:s0p0", "type": "paragraph", "label": "P0", "doc_id": doc_id},
        {"id": f"{doc_id}:s1p0", "type": "paragraph", "label": "P1", "doc_id": doc_id},
    ]
    edges = [
        {"source": f"{doc_id}:doc", "target": f"{doc_id}:s0", "type": "CONTAINS"},
        {"source": f"{doc_id}:doc", "target": f"{doc_id}:s1", "type": "CONTAINS"},
        {"source": f"{doc_id}:s0", "target": f"{doc_id}:s1", "type": "READING_ORDER"},
        {"source": f"{doc_id}:s0", "target": f"{doc_id}:s0p0", "type": "CONTAINS"},
        {"source": f"{doc_id}:s1", "target": f"{doc_id}:s1p0", "type": "CONTAINS"},
    ]
    await fake.load(nodes, edges)


async def test_fake_neighbors_returns_both_directions() -> None:
    fake = FakeGraphStore()
    await _load_two_section_doc(fake, "d1")
    result = await fake.neighbors("d1:s0")
    rels = {(r["node"]["id"], r["relationship"], r["direction"]) for r in result}
    assert ("d1:doc", "CONTAINS", "in") in rels
    assert ("d1:s1", "READING_ORDER", "out") in rels
    assert ("d1:s0p0", "CONTAINS", "out") in rels


async def test_fake_neighbors_unknown_id_returns_empty() -> None:
    fake = FakeGraphStore()
    await _load_two_section_doc(fake, "d1")
    assert await fake.neighbors("d1:ghost") == []


async def test_fake_document_structure_orders_sections_and_paragraphs() -> None:
    fake = FakeGraphStore()
    await _load_two_section_doc(fake, "d1")
    out = await fake.document_structure("d1")
    assert out["document"] == {"id": "d1:doc", "type": "document", "label": "ACME", "doc_id": "d1"}
    section_ids = [s["id"] for s in out["sections"]]
    assert section_ids == ["d1:s0", "d1:s1"]
    assert [p["id"] for p in out["sections"][0]["paragraphs"]] == ["d1:s0p0"]
    assert [p["id"] for p in out["sections"][1]["paragraphs"]] == ["d1:s1p0"]


async def test_fake_document_structure_unknown_doc_id() -> None:
    fake = FakeGraphStore()
    await _load_two_section_doc(fake, "d1")
    assert await fake.document_structure("no-such-doc") == {"document": None, "sections": []}


async def test_fake_reading_order_matches_document_structure_sections_without_paragraphs() -> None:
    fake = FakeGraphStore()
    await _load_two_section_doc(fake, "d1")
    out = await fake.reading_order("d1")
    assert [s["id"] for s in out] == ["d1:s0", "d1:s1"]
    assert all("paragraphs" not in s for s in out)


async def test_fake_document_structure_scopes_by_doc_id_across_two_documents() -> None:
    fake = FakeGraphStore()
    await _load_two_section_doc(fake, "d1")
    await _load_two_section_doc(fake, "d2")
    out1 = await fake.document_structure("d1")
    assert [s["id"] for s in out1["sections"]] == ["d1:s0", "d1:s1"]


async def _load_doc_with_table_and_figure(fake: FakeGraphStore, doc_id: str) -> None:
    nodes = [
        {"id": f"{doc_id}:doc", "type": "document", "label": "ACME", "doc_id": doc_id},
        {"id": f"{doc_id}:s0", "type": "section", "label": "Balance Sheet", "doc_id": doc_id},
        {"id": f"{doc_id}:t3", "type": "table", "label": "Table 3", "doc_id": doc_id},
        {"id": f"{doc_id}:f1", "type": "figure", "label": "Figure 1", "doc_id": doc_id},
    ]
    edges = [
        {"source": f"{doc_id}:doc", "target": f"{doc_id}:s0", "type": "CONTAINS"},
        {"source": f"{doc_id}:s0", "target": f"{doc_id}:t3", "type": "CONTAINS"},
        {"source": f"{doc_id}:s0", "target": f"{doc_id}:f1", "type": "CONTAINS"},
    ]
    await fake.load(nodes, edges)


async def test_fake_document_structure_surfaces_tables_and_figures_per_section() -> None:
    fake = FakeGraphStore()
    await _load_doc_with_table_and_figure(fake, "d1")
    out = await fake.document_structure("d1")
    section = out["sections"][0]
    assert [t["id"] for t in section["tables"]] == ["d1:t3"]
    assert section["tables"][0]["type"] == "table"
    assert section["tables"][0]["label"] == "Table 3"
    assert [f["id"] for f in section["figures"]] == ["d1:f1"]
    assert section["figures"][0]["type"] == "figure"


async def test_fake_document_structure_sorts_tables_numerically_not_lexicographically() -> None:
    fake = FakeGraphStore()
    nodes = [
        {"id": "d1:doc", "type": "document", "label": "ACME", "doc_id": "d1"},
        {"id": "d1:s0", "type": "section", "label": "S", "doc_id": "d1"},
        {"id": "d1:t10", "type": "table", "label": "Table 10", "doc_id": "d1"},
        {"id": "d1:t2", "type": "table", "label": "Table 2", "doc_id": "d1"},
    ]
    edges = [
        {"source": "d1:doc", "target": "d1:s0", "type": "CONTAINS"},
        {"source": "d1:s0", "target": "d1:t10", "type": "CONTAINS"},
        {"source": "d1:s0", "target": "d1:t2", "type": "CONTAINS"},
    ]
    await fake.load(nodes, edges)
    out = await fake.document_structure("d1")
    assert [t["id"] for t in out["sections"][0]["tables"]] == ["d1:t2", "d1:t10"]


async def test_fake_reading_order_excludes_paragraphs_tables_and_figures() -> None:
    fake = FakeGraphStore()
    await _load_doc_with_table_and_figure(fake, "d1")
    out = await fake.reading_order("d1")
    assert all("paragraphs" not in s and "tables" not in s and "figures" not in s for s in out)
