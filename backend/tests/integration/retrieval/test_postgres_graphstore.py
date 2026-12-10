"""PostgresGraphStore (ADR-0026) on a real Postgres: contract parity with
FakeGraphStore, replace-on-load, dangling edges, closed type vocabularies, the
erase cascade, and no cross-Report collision.

The fixture graph is built by the real `build_graph` and namespaced by
GraphLoadStage's own helpers, with 12 sections and 12 tables so that id string
order ("s10" < "s2", "t10" < "t2") differs from reading/numeric order -- the
ordering is really exercised, not passed by luck."""

import uuid
from collections.abc import Mapping

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from fdi.modules.documents.domain.graph import build_graph
from fdi.modules.documents.models import Document
from fdi.modules.retrieval.infrastructure.postgres_graph import PostgresGraphStore
from fdi.modules.retrieval.models import GraphEdgeRow, GraphNodeRow
from fdi.modules.retrieval.ports.graph import FakeGraphStore, GraphStore
from fdi.modules.retrieval.stages.graphload import _namespace_edge, _namespace_node

pytestmark = pytest.mark.integration

_SECTIONS = 12


def _ast() -> dict[str, object]:
    return {
        "title": "ACME Annual Report",
        "sections": [
            {
                "heading": f"Section {i}",
                "paragraphs": [f"s{i} para {j}" for j in range(3 if i % 2 else 1)],
                # Tables in REVERSE so t11 lands before t2 in emission order.
                "table_refs": [_SECTIONS - 1 - i] if i < _SECTIONS else [],
                "figure_refs": [i] if i % 3 == 0 else [],
            }
            for i in range(_SECTIONS)
        ],
    }


def _structure() -> dict[str, object]:
    return {"tables": [{"caption": {"content": f"Table {k}"}} for k in range(_SECTIONS)]}


def _graph(doc_id: str) -> tuple[list[Mapping[str, object]], list[Mapping[str, object]]]:
    g = build_graph(_ast(), _structure())
    nodes = [_namespace_node(doc_id, n) for n in g["nodes"]]  # type: ignore[union-attr]
    edges = [_namespace_edge(doc_id, e) for e in g["edges"]]  # type: ignore[union-attr]
    return nodes, edges


async def _new_document(session_factory: async_sessionmaker[AsyncSession]) -> str:
    doc_id = str(uuid.uuid4())
    async with session_factory() as s:
        s.add(Document(id=doc_id, checksum=uuid.uuid4().hex))
        await s.commit()
    return doc_id


async def _counts(
    session_factory: async_sessionmaker[AsyncSession], doc_id: str
) -> tuple[int, int]:
    async with session_factory() as s:
        n = await s.scalar(select(func.count()).select_from(GraphNodeRow)
                           .where(GraphNodeRow.doc_id == doc_id))
        e = await s.scalar(select(func.count()).select_from(GraphEdgeRow)
                           .where(GraphEdgeRow.doc_id == doc_id))
    return int(n or 0), int(e or 0)


@pytest.fixture
def pg(session_factory: async_sessionmaker[AsyncSession]) -> PostgresGraphStore:
    return PostgresGraphStore(session_factory)


async def test_it_satisfies_the_protocol(pg: PostgresGraphStore) -> None:
    assert isinstance(pg, GraphStore)


async def test_parity_with_fake_on_every_read(session_factory, pg: PostgresGraphStore) -> None:
    doc_id = await _new_document(session_factory)
    nodes, edges = _graph(doc_id)
    fake = FakeGraphStore()

    assert await pg.load(nodes, edges) == await fake.load(nodes, edges)
    assert await pg.document_structure(doc_id) == await fake.document_structure(doc_id)
    assert await pg.reading_order(doc_id) == await fake.reading_order(doc_id)

    def key(hit: Mapping[str, object]) -> tuple[str, str, str]:
        node = hit["node"]
        assert isinstance(node, Mapping)
        return (str(hit["direction"]), str(hit["relationship"]), str(node["id"]))

    for node_id in (f"{doc_id}:doc", f"{doc_id}:s2", f"{doc_id}:s10", f"{doc_id}:s1p1",
                    f"{doc_id}:t3", f"{doc_id}:missing"):
        assert sorted(await pg.neighbors(node_id), key=key) == sorted(
            await fake.neighbors(node_id), key=key
        ), node_id


async def test_ordering_is_reading_and_numeric_not_lexicographic(
    session_factory, pg: PostgresGraphStore
) -> None:
    doc_id = await _new_document(session_factory)
    await pg.load(*_graph(doc_id))
    structure = await pg.document_structure(doc_id)
    sections = structure["sections"]
    assert isinstance(sections, list)
    assert [s["id"] for s in sections] == [f"{doc_id}:s{i}" for i in range(_SECTIONS)]
    s1 = sections[1]
    assert [p["label"] for p in s1["paragraphs"]] == ["s1 para 0", "s1 para 1", "s1 para 2"]
    assert structure["document"] == {
        "id": f"{doc_id}:doc", "type": "document", "label": "ACME Annual Report", "doc_id": doc_id,
    }
    assert [s["id"] for s in await pg.reading_order(doc_id)] == [s["id"] for s in sections]


async def test_load_replaces_and_is_idempotent(session_factory, pg: PostgresGraphStore) -> None:
    doc_id = await _new_document(session_factory)
    nodes, edges = _graph(doc_id)
    first = await pg.load(nodes, edges)
    counts = await _counts(session_factory, doc_id)
    second = await pg.load(nodes, edges)
    assert first == second
    assert await _counts(session_factory, doc_id) == counts == (
        first["loaded_nodes"], first["loaded_edges"]
    )

    # A smaller reload leaves nothing of the old graph behind.
    await pg.load([n for n in nodes if n["type"] in {"document", "section"}], edges)
    structure = await pg.document_structure(doc_id)
    assert all(s["paragraphs"] == [] for s in structure["sections"])  # type: ignore[union-attr]


async def test_duplicate_input_ids_collapse_instead_of_failing(
    session_factory, pg: PostgresGraphStore
) -> None:
    doc_id = await _new_document(session_factory)
    node = {"id": f"{doc_id}:s0", "type": "section", "label": "S", "doc_id": doc_id}
    edge = {"source": f"{doc_id}:s0", "target": f"{doc_id}:s0", "type": "READING_ORDER"}
    assert await pg.load([node, node], [edge, edge]) == {"loaded_nodes": 1, "loaded_edges": 1}


async def test_a_dangling_edge_is_dropped_and_not_counted(
    session_factory, pg: PostgresGraphStore
) -> None:
    doc_id = await _new_document(session_factory)
    nodes = [{"id": f"{doc_id}:doc", "type": "document", "label": "D", "doc_id": doc_id}]
    edges = [{"source": f"{doc_id}:doc", "target": f"{doc_id}:s0", "type": "CONTAINS"}]
    assert await pg.load(nodes, edges) == {"loaded_nodes": 1, "loaded_edges": 0}
    assert await _counts(session_factory, doc_id) == (1, 0)


async def test_unknown_types_are_rejected_before_anything_is_written(
    session_factory, pg: PostgresGraphStore
) -> None:
    doc_id = await _new_document(session_factory)
    await pg.load(*_graph(doc_id))
    before = await _counts(session_factory, doc_id)
    with pytest.raises(ValueError, match="unknown graph node type"):
        await pg.load([{"id": f"{doc_id}:x", "type": "chapter", "label": "", "doc_id": doc_id}], [])
    with pytest.raises(ValueError, match="unknown graph edge type"):
        await pg.load(
            [{"id": f"{doc_id}:a", "type": "section", "label": "", "doc_id": doc_id}],
            [{"source": f"{doc_id}:a", "target": f"{doc_id}:a", "type": "NEXT"}],
        )
    assert await _counts(session_factory, doc_id) == before


async def test_the_check_constraints_back_the_vocabulary(session_factory) -> None:
    """Even a writer that bypasses the store cannot store an unknown type."""
    doc_id = await _new_document(session_factory)
    async with session_factory() as s:
        s.add(GraphNodeRow(id=f"{doc_id}:x", doc_id=doc_id, type="chapter", label=None))
        with pytest.raises(IntegrityError):
            await s.commit()


async def test_erasing_the_document_cascades_the_graph_in_the_same_transaction(
    session_factory, pg: PostgresGraphStore
) -> None:
    doc_id = await _new_document(session_factory)
    await pg.load(*_graph(doc_id))
    assert (await _counts(session_factory, doc_id))[0] > 0
    async with session_factory() as s:
        await s.execute(delete(Document).where(Document.id == doc_id))
        # Visible inside the eraser's own transaction, before commit.
        inside = await s.scalar(select(func.count()).select_from(GraphNodeRow)
                                .where(GraphNodeRow.doc_id == doc_id))
        assert inside == 0
        await s.commit()
    assert await _counts(session_factory, doc_id) == (0, 0)


async def test_delete_document_removes_only_that_report(
    session_factory, pg: PostgresGraphStore
) -> None:
    a, b = await _new_document(session_factory), await _new_document(session_factory)
    await pg.load(*_graph(a))
    await pg.load(*_graph(b))
    await pg.delete_document(a)
    assert await _counts(session_factory, a) == (0, 0)
    assert (await _counts(session_factory, b))[0] > 0
    assert await pg.document_structure(a) == {"document": None, "sections": []}


async def test_two_reports_with_the_same_bare_ids_do_not_collide(
    session_factory, pg: PostgresGraphStore
) -> None:
    a, b = await _new_document(session_factory), await _new_document(session_factory)
    await pg.load(*_graph(a))
    await pg.load(*_graph(b))
    sa, sb = await pg.document_structure(a), await pg.document_structure(b)
    assert len(sa["sections"]) == len(sb["sections"]) == _SECTIONS  # type: ignore[arg-type]
    assert all(str(s["id"]).startswith(f"{a}:") for s in sa["sections"])  # type: ignore[union-attr]
    neighbors = await pg.neighbors(f"{a}:doc")
    assert neighbors and all(str(h["node"]["id"]).startswith(f"{a}:")  # type: ignore[index]
                             for h in neighbors)


async def test_a_missing_label_stays_none(session_factory, pg: PostgresGraphStore) -> None:
    doc_id = await _new_document(session_factory)
    node = {"id": f"{doc_id}:doc", "type": "document", "label": None, "doc_id": doc_id}
    await pg.load([node], [])
    structure = await pg.document_structure(doc_id)
    assert structure["document"]["label"] is None  # type: ignore[index]
