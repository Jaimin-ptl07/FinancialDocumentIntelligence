"""`fog_mapping` on Postgres and MinIO (E2 spec §6.1): a failed call is tried again or named
as a gap, and a Retry asks only for what is missing and brings the figures up to date.

The rules are also covered without a database, in
tests/unit/facts/test_fog_mapping_answers.py and tests/unit/documents/test_filling.py."""

import asyncio
import uuid
from collections.abc import AsyncIterator
from datetime import date
from decimal import Decimal
from typing import Any

import pytest
import sqlalchemy as sa

from fdi.modules.documents import NoSuchRun, ReportBusy
from fdi.modules.documents.domain.keys import output_hash
from fdi.modules.documents.models import PaidAnswer, ProcessingRun, ServiceHealth, StageRun
from fdi.modules.extraction.domain.extractor import ExtractResult
from fdi.modules.facts import FinancialFactService
from fdi.modules.facts.domain.fog.mapping import CHECK_QUESTION
from fdi.modules.facts.models import FinancialObservationRow
from fdi.modules.facts.stages.fog_mapping import build_mapping
from fdi.modules.usage.models import LlmUsageEvent
from fdi.shared.llm.pricing import LlmCallUsage
from tests.integration.financial_fixtures import (
    SCHEMA,
    ReportSpec,
    Row,
    _artifacts,
    seed_company,
)
from tests.integration.step_worker import StepWorker
from tests.unit.documents.test_failures import from_openai, given_up

pytestmark = pytest.mark.integration

# Two groups of lines. In each the model has to map one.
SPEC = ReportSpec(
    "acme-2026", "FY2025-26", date(2026, 3, 31),
    rows=[Row("Turnover", None, "2,67,021", "2,55,000")],
    balance_sheet=[Row("Total current assets", None, "1,35,705", "1,23,011"),
                   Row("Short-term obligations", None, "60,914", "53,001")])
PROFIT, BALANCE = "profit_and_loss", "balance_sheet"
CHECK = "is Azure there?"
ANSWERS = {PROFIT: "RFOGRS", BALANCE: "TOTCLR"}
COST = Decimal("0.3325")  # of one call: (1000 * 2.5 + 100 * 10) / 1e6 USD, at 95 INR
MISSING_PROFIT = {"line_groups": [{"basis": "consolidated", "title": PROFIT}]}


class Model:
    """An `ExtractorClient`, which fails for the questions in `errors`."""

    def __init__(self) -> None:
        self.asked: list[str] = []
        self.errors: dict[str, Exception] = {}

    def extract(self, *, system: str, user: str, meta: object) -> ExtractResult:
        group = (CHECK if user == CHECK_QUESTION
                 else PROFIT if f"TITLE: {PROFIT}\n" in user else BALANCE)
        self.asked.append(group)
        if group in self.errors:
            raise self.errors[group]
        return ExtractResult({"1": ANSWERS.get(group)}, LlmCallUsage(
            model="gpt-4o", input_tokens=1000, output_tokens=100, duration_ms=5))


class MappedReport(StepWorker):
    """A Report whose lines were read, and which is filed under a Company of its own."""

    def __init__(self, session_factory: Any, store: Any, doc_id: str) -> None:
        super().__init__(session_factory, store, doc_id)
        self.model = Model()
        self.services["extractor"] = self.model

    async def process(self, stage: str, *, retry: bool = False) -> None:
        """Ask for `stage` and deliver every step, without the waits between attempts."""
        await self.request(stage, retry_of=(await self.run()).id if retry else None)
        await self.finish_all()

    async def finish_all(self) -> None:
        for _ in range(40):
            queued = await self.queued()
            if not queued:
                return
            async with self.sf() as s:
                await s.execute(
                    sa.update(StageRun)
                    .where(StageRun.doc_id == self.doc_id, StageRun.status == "queued")
                    .values(available_at=sa.func.clock_timestamp()))
                await s.commit()
            await self.deliver(queued[0])
        raise AssertionError(f"it goes on for ever: {await self.statuses()}")

    async def ends(self, stage: str) -> list[str]:
        return [s.error_kind or s.status for s in await self.steps(stage)]

    async def mapping(self) -> StageRun:
        return (await self.steps("fog_mapping"))[-1]

    async def figures(self) -> set[str]:
        """The Concepts the Report has figures for."""
        async with self.sf() as s:
            return set(await s.scalars(
                sa.select(FinancialObservationRow.concept)
                .where(FinancialObservationRow.doc_id == self.doc_id)))

    async def paid_so_far(self) -> tuple[int, int, Decimal]:
        """Saved answers, usage records of calls that were answered, and the runs' cost."""
        async with self.sf() as s:
            answers = await s.scalar(
                sa.select(sa.func.count()).select_from(PaidAnswer)
                .where(PaidAnswer.doc_id == self.doc_id))
            calls = await s.scalar(
                sa.select(sa.func.count()).select_from(LlmUsageEvent)
                .where(LlmUsageEvent.doc_id == self.doc_id, LlmUsageEvent.status == "ok"))
            cost = await s.scalar(
                sa.select(sa.func.sum(ProcessingRun.cost_inr))
                .where(ProcessingRun.doc_id == self.doc_id))
        return answers or 0, calls or 0, cost or Decimal(0)

    async def lose(self, stage: str) -> None:
        """Its stored result disappears from MinIO."""
        key = (await self.steps(stage))[-1].artifact_key
        await asyncio.to_thread(self.store._client.remove_object, self.store._bucket, key)
        assert not await self.store.exists(key)


@pytest.fixture(autouse=True)
async def _every_service_is_there(session_factory: Any) -> AsyncIterator[None]:
    """Every test of the database shares these rows."""
    async def clean() -> None:
        async with session_factory() as s:
            await s.execute(sa.delete(ServiceHealth))
            await s.commit()

    await clean()
    yield
    await clean()


@pytest.fixture
async def report(session_factory: Any, store: Any) -> AsyncIterator[MappedReport]:
    async with session_factory() as s:
        await FinancialFactService(session=s, store=store).seed_concepts(SCHEMA)
        await s.commit()
        seeded = await seed_company(s, store, {"2026": SPEC})
    report = MappedReport(session_factory, store, seeded.docs["2026"])
    yield report
    await report.close_what_is_open()


@pytest.fixture
async def with_gap(report: MappedReport) -> MappedReport:
    """Azure refused one group, and would answer now."""
    report.model.errors = {PROFIT: from_openai(400)}
    await report.process("fog_mapping")
    report.model.errors = {}
    report.model.asked.clear()
    return report


async def test_without_failures_the_result_is_what_it_always_was(report: MappedReport) -> None:
    await report.process("fog_mapping")
    step = await report.mapping()
    expected = build_mapping(
        _artifacts(report.doc_id, SPEC)["fog_objects"], SCHEMA, client=Model(), store=None)
    assert step.status == "done" and step.gaps is None
    assert step.output_hash == output_hash(expected)
    assert step.input_hash and step.input_hash in (step.artifact_key or "")
    assert await report.figures() == {"RFOGRS", "TOTCAR", "TOTCLR"}
    assert await report.paid_so_far() == (2, 2, 2 * COST)
    assert (await report.run()).outcome == "complete"


async def test_a_temporary_failure_is_tried_again_and_not_stored_as_final(
    report: MappedReport,
) -> None:
    report.model.errors = {PROFIT: given_up("timeout")}
    await report.request("fog_mapping")
    first = await report.deliver("fog_mapping")
    assert (first.status, first.error_kind, first.artifact_key) == (
        "failed", "unavailable", None)
    assert await report.queued() == ["fog_mapping"]
    assert await report.paid_so_far() == (1, 2, 2 * COST), "an answer, and one only for a sign"
    report.model.errors = {}
    await report.finish_all()
    second = await report.mapping()
    assert (second.status, second.attempt, second.gaps) == ("done", 2, None)
    assert report.model.asked == [BALANCE, PROFIT, CHECK, PROFIT]
    assert await report.figures() == {"RFOGRS", "TOTCAR", "TOTCLR"}


async def test_a_bug_in_every_call_stops_the_step(report: MappedReport) -> None:
    report.model.errors = {PROFIT: KeyError("a bug"), BALANCE: KeyError("a bug")}
    await report.process("fog_mapping")
    assert set(await report.ends("fog_mapping")) == {"code_error"}
    assert (await report.run()).outcome == "stopped"


async def test_a_refused_group_is_a_gap_and_the_others_keep_their_mapping(
    with_gap: MappedReport,
) -> None:
    assert await with_gap.ends("fog_mapping") == ["done"]
    step = await with_gap.mapping()
    assert step.gaps == MISSING_PROFIT
    assert (await with_gap.store.get_json(step.artifact_key))["gaps"] == MISSING_PROFIT
    assert await with_gap.figures() == {"TOTCAR", "TOTCLR"}
    run = await with_gap.run()
    assert (run.outcome, run.gaps) == ("with_gaps", {"fog_mapping": MISSING_PROFIT})


async def test_a_retry_asks_only_what_is_missing_and_updates_the_figures(
    with_gap: MappedReport,
) -> None:
    first = await with_gap.mapping()
    earlier = await with_gap.store.get_json(first.artifact_key)
    await with_gap.process("fog_mapping", retry=True)
    filled = await with_gap.mapping()
    assert with_gap.model.asked == [PROFIT]
    assert (filled.status, filled.gaps) == ("done", None)
    assert filled.artifact_key != first.artifact_key and filled.input_hash == first.input_hash
    assert await with_gap.store.get_json(first.artifact_key) == earlier
    for stage in ("fog_reason", "facts"):
        assert await with_gap.ends(stage) == ["done", "done"]
    assert await with_gap.figures() == {"RFOGRS", "TOTCAR", "TOTCLR"}
    assert await with_gap.paid_so_far() == (2, 2, 2 * COST)
    run = await with_gap.run()
    assert (run.outcome, run.gaps) == ("complete", None) and run.cost_inr == COST


async def test_reprocessing_asks_nothing_and_keeps_what_a_retry_filled(
    with_gap: MappedReport,
) -> None:
    await with_gap.process("fog_mapping")
    assert with_gap.model.asked == [] and (await with_gap.mapping()).gaps == MISSING_PROFIT
    await with_gap.process("fog_mapping", retry=True)
    filled = await with_gap.mapping()
    await with_gap.process("fog_mapping")
    again = await with_gap.mapping()
    assert (again.artifact_key, again.gaps) == (filled.artifact_key, None)
    assert with_gap.model.asked == [PROFIT]
    assert await with_gap.figures() == {"RFOGRS", "TOTCAR", "TOTCLR"}


async def test_two_retries_at_once_are_one_and_ask_once(with_gap: MappedReport) -> None:
    with_gap.model.errors = {PROFIT: from_openai(400)}
    earlier = (await with_gap.run()).id
    await asyncio.gather(*(with_gap.request("fog_mapping", retry_of=earlier) for _ in range(2)))
    assert await with_gap.queued() == ["fog_mapping"]
    await with_gap.finish_all()
    assert with_gap.model.asked == [PROFIT]
    run = await with_gap.run()
    assert (run.retry_of, run.outcome) == (earlier, "with_gaps")


async def test_only_a_run_of_the_same_report_can_be_retried(
    with_gap: MappedReport, session_factory: Any, store: Any
) -> None:
    async with session_factory() as s:
        other = await seed_company(s, store, {"2026": SPEC})
    another = MappedReport(session_factory, store, other.docs["2026"])
    foreign = (await with_gap.run()).id
    for run_id in (foreign, str(uuid.uuid4())):
        with pytest.raises(NoSuchRun):
            await another.request("fog_mapping", retry_of=run_id)
    assert await another.steps() == []


async def test_a_retry_does_not_join_another_open_run(with_gap: MappedReport) -> None:
    earlier = (await with_gap.run()).id
    await with_gap.request("fog_reason")
    with pytest.raises(ReportBusy):
        await with_gap.request("fog_mapping", retry_of=earlier)


async def test_a_lost_result_is_made_again_from_the_answers(report: MappedReport) -> None:
    await report.process("fog_mapping")
    await report.lose("fog_mapping")
    await report.lose("fog_reason")
    await report.process("fog_reason")
    assert await report.ends("fog_mapping") == ["done", "done"]
    assert report.model.asked == [BALANCE, PROFIT]
    assert await report.paid_so_far() == (2, 2, 2 * COST)
    assert (await report.run()).outcome == "complete"


async def test_a_lost_result_with_a_gap_is_not_made_again_by_itself(
    with_gap: MappedReport,
) -> None:
    """To ask for what was missing in it costs money."""
    await with_gap.lose("fog_mapping")
    await with_gap.lose("fog_reason")
    await with_gap.process("fog_reason")
    assert await with_gap.ends("fog_mapping") == ["done"]
    assert await with_gap.ends("fog_reason") == ["done", "missing_input"]
    assert with_gap.model.asked == []


async def test_a_result_from_before_answers_were_saved_is_not_paid_for_again(
    with_gap: MappedReport,
) -> None:
    step = await with_gap.mapping()
    body = dict(await with_gap.store.get_json(step.artifact_key))
    del body["gaps"]
    await with_gap.store.put_json(step.artifact_key, body)
    async with with_gap.sf() as s:
        await s.execute(sa.delete(PaidAnswer).where(PaidAnswer.doc_id == with_gap.doc_id))
        await s.execute(sa.update(StageRun).where(StageRun.id == step.id)
                        .values(gaps=None, processing_run_id=None))
        await s.commit()
    await with_gap.process("fog_mapping", retry=True)
    assert (await with_gap.mapping()).gaps == {"line_groups": [], "unnamed": 1}
    assert with_gap.model.asked == []
