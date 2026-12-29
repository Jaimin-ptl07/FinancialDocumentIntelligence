"""The engine's per-Field cache (S3, ADR-0004), against real Postgres/MinIO.

Asserted through what reaches the model (which Fields each call carried)
and what is stored -- never internal call order. Covers the names-only cache
bug the old per-document cache had: adding a Field re-extracted everything,
and rewording one never re-read it."""

import pytest
from sqlalchemy import select

from fdi.modules.documents.models import Document
from fdi.modules.extraction.domain.batches import CallLimits
from fdi.modules.extraction.domain.extractor import FieldSpec
from fdi.modules.extraction.models import FieldRead
from fdi.modules.extraction.services.extractor.orchestrator import (
    EngineField,
    document_engine_field,
    extract_document,
    extract_fields,
)
from fdi.modules.extraction.services.extractor.prompting import ExtractContext
from fdi.modules.retrieval.ports.embeddings import FakeEmbeddingClient
from fdi.modules.retrieval.ports.vector import FakeVectorStore
from tests.integration.extraction_support import AnsweringClient, indexed_report

pytestmark = pytest.mark.integration


@pytest.fixture
def fakes() -> tuple[FakeEmbeddingClient, FakeVectorStore]:
    return FakeEmbeddingClient(dim=8), FakeVectorStore()


@pytest.fixture
async def report(session_factory, store, fakes) -> str:
    embedder, vector_store = fakes
    return await indexed_report(session_factory, store, embedder=embedder,
                                vector_store=vector_store)


def _spec(path: str, *, prompt: str = "", unit: str = "PL") -> FieldSpec:
    return FieldSpec(
        field_name=path, data_type="decimal", retrieval_query="Revenue from operations",
        keywords=(path,), extraction_prompt=prompt or f"Extract {path}.", enum_values=None,
        module_id=1, module_name="P&L", unit_id=unit, unit_title="Profit and Loss",
        field_path=path, locator_keywords=("revenue",), tag=path,
    )


async def _extract(session_factory, store, fakes, doc_id, specs, client, **kw):
    embedder, vector_store = fakes
    async with session_factory() as s:
        doc = await s.get(Document, doc_id)
        ctx = ExtractContext(session=s, store=store, embedder=embedder,
                             vector_store=vector_store, doc_id=doc_id, doc_key=doc.doc_key,
                             version=doc.version)
        return await extract_document(ctx=ctx, fields=specs, client=client, **kw)


async def test_adding_one_field_extracts_only_that_field(
    session_factory, store, fakes, report
) -> None:
    client = AnsweringClient({"A": 1000.0, "B": 800.0, "C": 200.0})
    first = await _extract(session_factory, store, fakes, report,
                           [_spec("A"), _spec("B")], client)
    assert client.calls == [["A", "B"]]
    assert [f["value"] for f in first["fields"]] == [1000.0, 800.0]

    second = await _extract(session_factory, store, fakes, report,
                            [_spec("A"), _spec("B"), _spec("C")], client)
    assert client.calls[1:] == [["C"]], "only the new Field reaches the model"
    assert [f["value"] for f in second["fields"]] == [1000.0, 800.0, 200.0]

    await _extract(session_factory, store, fakes, report,
                   [_spec("A"), _spec("B"), _spec("C")], client)
    assert len(client.calls) == 2, "nothing changed, so nothing is paid for"


async def test_a_reworded_field_is_reread_and_only_it(
    session_factory, store, fakes, report
) -> None:
    client = AnsweringClient()
    await _extract(session_factory, store, fakes, report, [_spec("A"), _spec("B")], client)
    await _extract(session_factory, store, fakes, report,
                   [_spec("A"), _spec("B", prompt="Extract B, net of rebates.")], client)
    assert client.calls == [["A", "B"], ["B"]]


async def test_force_rereads_and_keeps_the_old_read_superseded(
    session_factory, store, fakes, report
) -> None:
    client = AnsweringClient({"A": 1.0})
    await _extract(session_factory, store, fakes, report, [_spec("A")], client)
    client.values["A"] = 2.0
    again = await _extract(session_factory, store, fakes, report, [_spec("A")], client,
                           force=True)
    assert again["fields"][0]["value"] == 2.0
    field_id = document_engine_field(_spec("A")).field_id
    async with session_factory() as s:
        reads = (await s.execute(
            select(FieldRead).where(FieldRead.doc_id == report, FieldRead.field_id == field_id)
            .order_by(FieldRead.created_at)
        )).scalars().all()
    assert [(r.value, r.superseded_at is None) for r in reads] == [(1.0, False), (2.0, True)]


async def test_a_failed_call_is_stored_as_failed_and_retried_next_time(
    session_factory, store, fakes, report
) -> None:
    broken = AnsweringClient(fail=lambda paths: True)
    out = await _extract(session_factory, store, fakes, report, [_spec("A")], broken)
    assert out["fields"][0]["value"] is None
    field_id = document_engine_field(_spec("A")).field_id
    async with session_factory() as s:
        read = (await s.execute(select(FieldRead).where(
            FieldRead.doc_id == report, FieldRead.field_id == field_id,
            FieldRead.superseded_at.is_(None),
        ))).scalar_one()
    assert read.status == "failed"
    assert "model unavailable" in (read.error or "")

    healed = AnsweringClient({"A": 5.0})
    out = await _extract(session_factory, store, fakes, report, [_spec("A")], healed)
    assert healed.calls == [["A"]], "a failed read is never served as an answer"
    assert out["fields"][0]["value"] == 5.0


async def test_a_field_the_model_skips_is_failed_not_cached_as_absent(
    session_factory, store, fakes, report
) -> None:
    class Skipping(AnsweringClient):
        def extract(self, *, system: str, user: str, meta=None):  # type: ignore[no-untyped-def]
            result = super().extract(system=system, user=user, meta=meta)
            return type(result)(data={k: v for k, v in result.data.items() if k != "B"})

    client = Skipping()
    await _extract(session_factory, store, fakes, report, [_spec("A"), _spec("B")], client)
    assert client.calls == [["A", "B"], ["B"]], "asked once more, then given up"
    await _extract(session_factory, store, fakes, report, [_spec("A"), _spec("B")], client)
    assert client.calls[2:] == [["B"], ["B"]], "the next run asks for it, and only it"


async def _reads(session_factory, report: str, path: str) -> list[FieldRead]:
    field_id = document_engine_field(_spec(path)).field_id
    async with session_factory() as s:
        return list((await s.execute(
            select(FieldRead).where(FieldRead.doc_id == report, FieldRead.field_id == field_id)
            .order_by(FieldRead.created_at)
        )).scalars())


async def test_a_follow_up_answers_what_the_first_reply_left_out(
    session_factory, store, fakes, report
) -> None:
    """#184: the reply that stops early costs a second call, not a run."""
    class StopsEarly(AnsweringClient):
        def extract(self, *, system: str, user: str, meta=None):  # type: ignore[no-untyped-def]
            result = super().extract(system=system, user=user, meta=meta)
            keep = 1 if len(self.calls) == 1 else None
            return type(result)(data=dict(list(result.data.items())[:keep]))

    client = StopsEarly({"A": 1.0, "B": 2.0, "C": 3.0})
    specs = [_spec("A"), _spec("B"), _spec("C")]
    out = await _extract(session_factory, store, fakes, report, specs, client)
    assert client.calls == [["A", "B", "C"], ["B", "C"]]
    assert [f["value"] for f in out["fields"]] == [1.0, 2.0, 3.0]
    assert all("call_round" not in f["source"] for f in out["fields"])
    [read] = await _reads(session_factory, report, "B")
    assert read.status == "extracted" and read.provenance["call_round"] == 2
    await _extract(session_factory, store, fakes, report, specs, client)
    assert len(client.calls) == 2, "an answer from a follow-up is cached like any other"


async def test_splitting_a_group_differently_keeps_its_stored_reads(
    session_factory, store, fakes, report
) -> None:
    specs = [_spec("A"), _spec("B"), _spec("C")]
    whole = AnsweringClient()
    await _extract(session_factory, store, fakes, report, specs, whole)
    split = AnsweringClient()
    split.call_limits = CallLimits(max_fields_per_call=1)  # type: ignore[attr-defined]
    await _extract(session_factory, store, fakes, report, specs, split)
    assert whole.calls == [["A", "B", "C"]] and split.calls == []
    await _extract(session_factory, store, fakes, report, specs, split, force=True)
    assert split.calls == [["A"], ["B"], ["C"]]


async def test_a_forced_read_that_fails_does_not_hide_the_value_it_replaces(
    session_factory, store, fakes, report
) -> None:
    """Seen on 2026-12-29: TCS standalone total income, 230974, was replaced
    by a read the model left unanswered."""
    good = AnsweringClient({"A": 230974.0})
    await _extract(session_factory, store, fakes, report, [_spec("A")], good)
    broken = AnsweringClient(fail=lambda paths: True)
    out = await _extract(session_factory, store, fakes, report, [_spec("A")], broken,
                         force=True)
    assert out["fields"][0]["value"] is None, "this request says what this read found"
    reads = await _reads(session_factory, report, "A")
    assert [(r.status, r.superseded_at is None) for r in reads] == [
        ("extracted", True), ("failed", False)]
    again = await _extract(session_factory, store, fakes, report, [_spec("A")], broken)
    assert again["fields"][0]["value"] == 230974.0
    assert len(broken.calls) == 1, "the earlier value is still fresh"


async def test_a_failed_reread_of_a_failed_read_takes_its_place(
    session_factory, store, fakes, report
) -> None:
    broken = AnsweringClient(fail=lambda paths: True)
    for _ in range(2):
        await _extract(session_factory, store, fakes, report, [_spec("A")], broken)
    reads = await _reads(session_factory, report, "A")
    assert [(r.status, r.superseded_at is None) for r in reads] == [
        ("failed", False), ("failed", True)]


async def test_no_retrieval_is_a_failure_not_an_answer(session_factory, store, report) -> None:
    """Without an embedder/vector store nothing was searched: the read is
    `failed`, so the value is retried once retrieval works -- never cached
    as "not in this Report"."""
    client = AnsweringClient()
    async with session_factory() as s:
        doc = await s.get(Document, report)
        ctx = ExtractContext(session=s, store=store, embedder=None, vector_store=None,
                             doc_id=report, doc_key=doc.doc_key, version=doc.version)
        [result] = await extract_fields(
            ctx=ctx, fields=[document_engine_field(_spec("A"))], client=client
        )
    assert client.calls == []
    assert result.read.status == "failed"
    assert "not configured" in (result.read.error or "")


async def test_a_different_model_deployment_makes_reads_stale(
    session_factory, store, fakes, report
) -> None:
    first = AnsweringClient()
    await _extract(session_factory, store, fakes, report, [_spec("A")], first)
    other = AnsweringClient()
    other.model_id = "another-deployment"  # type: ignore[misc]
    await _extract(session_factory, store, fakes, report, [_spec("A")], other)
    assert other.calls == [["A"]]


async def test_derived_fields_are_refused_by_the_engine(
    session_factory, store, fakes, report
) -> None:
    from dataclasses import replace

    embedder, vector_store = fakes
    derived = EngineField("d", "h", replace(_spec("T"), origin="derived"))
    async with session_factory() as s:
        doc = await s.get(Document, report)
        ctx = ExtractContext(session=s, store=store, embedder=embedder,
                             vector_store=vector_store, doc_id=report, doc_key=doc.doc_key,
                             version=doc.version)
        with pytest.raises(ValueError, match="derived"):
            await extract_fields(ctx=ctx, fields=[derived], client=AnsweringClient())
