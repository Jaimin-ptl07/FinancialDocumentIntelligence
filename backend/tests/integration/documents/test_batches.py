"""Batches on Postgres and MinIO (E2 spec §4.1, §4.2): what holds a Report back, in which
order steps are sent, what a Batch makes, how it ends, and its routes.

What a step does when its Batch is paused is also covered without a database, in
tests/unit/documents/test_batches.py."""

import asyncio
import uuid
from collections.abc import Callable
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import func, select

from fdi.modules.audit.models import AuditEventRow
from fdi.modules.documents import (
    BatchRefused,
    DispatchLimits,
    DocumentRepository,
    FailureKind,
    HeldByBatch,
    RegistryRepository,
    close_open_steps,
    repair_runs,
    stop_waiting_steps,
)
from fdi.modules.documents.domain.lanes import Lanes
from fdi.modules.documents.domain.semantic import CLASSIFY_PROMPT
from fdi.modules.documents.models import ServiceHealth, StageRun
from fdi.modules.documents.pipeline.failures import BreakerRules, RetryRules, Service
from fdi.modules.documents.repositories.batches import BatchReport, BatchRepository, BatchRow
from fdi.modules.documents.repositories.health import HealthRepository
from fdi.modules.documents.repositories.steps import StepRepository
from fdi.modules.documents.services import batches as service
from fdi.modules.documents.services.batches import Added
from fdi.modules.identity.repository import UserRepository
from fdi.modules.llmops import PinnedVersions
from fdi.shared.llm.call import Prompt
from tests.integration.companies.test_company_filings_api import (  # noqa: F401
    create_company,
    pdf,
    started,
    upload,
)
from tests.integration.documents.test_dispatching import (  # noqa: F401
    Broker,
    ago,
    broker,
    new_report,
    send,
    start,
    sweep,
)
from tests.integration.documents.test_leased_steps import Report
from tests.integration.documents.test_ocr_operations import Scanned
from tests.integration.documents.test_paid_answers import (  # noqa: F401
    COST,
    Labelled,
    _every_service_is_there,
    at,
)
from tests.integration.documents.test_step_retries import (  # noqa: F401
    _nothing_left_open,
    failing,
)
from tests.unit.documents.test_failures import from_openai
from tests.unit.documents.test_ocr_operations import Killed, nothing, raising

# ruff: noqa: F811 -- pytest's fixtures are imported, and named as parameters

pytestmark = pytest.mark.integration

DAY = 24 * 3600


class Batch:
    """A Batch, changed as its routes change it: each in a transaction of its own."""

    def __init__(self, session_factory: Any, batch_id: str, owner_id: str) -> None:
        self.sf, self.id, self.owner_id = session_factory, batch_id, owner_id

    async def add(self, *reports: Report) -> Added:
        async with self.sf() as s:
            added = await service.add_reports(
                s, reports[0].resolver, self.id, [r.id for r in reports],
                requested_by=self.owner_id)
            await s.commit()
        return added

    async def _change(self, change: Callable[..., Any], *args: object) -> None:
        async with self.sf() as s:
            await change(s, self.id, *args)
            await s.commit()

    async def start(self) -> None:
        await self._change(service.start_batch)

    async def pause(self) -> None:
        await self._change(service.pause_batch)

    async def resume(self) -> None:
        await self._change(service.resume_batch)

    async def remove(self, report: Report) -> None:
        await self._change(service.remove_report, report.id)

    async def row(self) -> BatchRow:
        async with self.sf() as s:
            row = await BatchRepository(s).get(self.id)
        assert row is not None
        return row

    async def status(self) -> str:
        return (await self.row()).status

    async def totals(self) -> tuple[dict[str | None, int], Decimal]:
        async with self.sf() as s:
            totals = (await BatchRepository(s).totals([self.id]))[self.id]
        return totals.outcomes, totals.spent_inr

    async def reports(self) -> list[BatchReport]:
        async with self.sf() as s:
            return list(await BatchRepository(s).reports(self.id))


@pytest.fixture
def new_batch(session_factory):
    async def create(*reports: Report, name: str = "Ten banks", running: bool = False) -> Batch:
        async with session_factory() as s:
            owner = await UserRepository(s).create(
                email=f"admin-{uuid.uuid4().hex}@example.test", password_hash="x")
            batch_id = await service.create_batch(
                s, name=name, owner_id=owner.id, spending_limit_inr=Decimal(100))
            await s.commit()
        batch = Batch(session_factory, batch_id, owner.id)
        if reports:
            assert (await batch.add(*reports)).refused == ()
        if running:
            await batch.start()
        return batch

    return create


async def finish(report: Report) -> None:
    """Deliver every step to the end, without the waits between attempts."""
    for _ in range(60):
        queued = [name for name, status in await report.statuses() if status == "queued"]
        if not queued:
            return
        for name in queued:
            await report.retry_now(name)
            await report.deliver(name)
    raise AssertionError(f"it goes on for ever: {await report.statuses()}")


async def finish_up_to_d(report: Report) -> None:
    for stage in ("a", "b", "c"):
        await report.deliver(stage)
    assert (await report.statuses())[-1] == ("d", "queued")


# --- starting, pausing, resuming ------------------------------------------------------------


async def test_nothing_runs_until_the_batch_starts(
    new_report, new_batch, broker: Broker
) -> None:
    report = await new_report(request=None)
    batch = await new_batch(report)
    assert await report.statuses() == [("a", "queued")], "its first step waits already"
    assert await send(report, broker) == 0
    assert await report.deliver("a") == () and report.stages["a"].calls == 0
    assert await sweep(report) == 0 and await repair_runs(report.sf, report.resolver) == 0
    assert (await batch.row()).started_at is None

    await batch.start()
    assert await send(report, broker) == 1
    await report.drain()
    assert await report.outcome() == "complete"
    row = await batch.row()
    assert row.status == "finished" and row.started_at and row.finished_at
    [seen] = await batch.reports()
    assert (seen.doc_id, seen.outcome, seen.failures) == (report.id, "complete", ())
    assert seen.minutes is not None and 0 <= seen.minutes < 5


async def test_pause_and_resume(new_report, new_batch, broker: Broker) -> None:
    report = await new_report(request=None)
    batch = await new_batch(report, running=True)
    began = (await batch.row()).started_at

    async def pause() -> None:
        await batch.pause()

    report.stages["a"].during = pause
    assert await send(report, broker) == 1
    assert len(await report.deliver("a")) == 2, "a step that asks no model finishes"
    row = await batch.row()
    assert (row.status, row.pause_reason) == ("paused", "person")
    assert await send(report, broker) == 0
    await report.deliver("b")
    assert report.stages["b"].calls == 0

    await batch.resume()
    row = await batch.row()
    assert (row.status, row.pause_reason, row.started_at) == ("running", None, began)
    await report.drain()
    assert await batch.status() == "finished"


async def test_what_a_batch_can_do_depends_on_its_state(new_report, new_batch) -> None:
    report = await new_report(request=None)
    batch = await new_batch()
    with pytest.raises(BatchRefused, match="no Report"):
        await batch.start()
    await batch.add(report)
    for change in (batch.pause, batch.resume):
        with pytest.raises(BatchRefused, match="has not started"):
            await change()
    await batch.start()
    for change in (batch.start, batch.resume, lambda: batch.remove(report)):
        with pytest.raises(BatchRefused, match="is running"):
            await change()
    await report.drain()
    for change in (batch.start, batch.pause, batch.resume,
                   lambda: batch.add(report)):
        with pytest.raises(BatchRefused, match="has finished"):
            await change()


@pytest.fixture
async def labelled(session_factory: Any, store: Any, postgres_url: str) -> Labelled:
    """`semantic`, which will ask for five sections, and nothing asked for yet."""
    report = Labelled(session_factory, store, postgres_url)
    await report.create()
    return report


async def test_pause_stops_semantic_after_its_current_call(
    labelled: Labelled, new_batch, broker: Broker, session_factory
) -> None:
    """The same row waits again with the same attempt, and no answer is paid for twice."""
    batch = await new_batch(labelled, running=True)
    await labelled.deliver("ast")
    labelled.client.before = at("S2", lambda: labelled.from_another_process(
        "UPDATE processing_batch SET status = 'paused', pause_reason = 'person' "
        f"WHERE id = '{batch.id}'"))
    step = await labelled.label(rules=RetryRules())
    assert (step.status, step.attempt, step.error_kind) == ("queued", 1, None)
    assert (step.lease_token, step.started_at, step.heartbeat_at, step.dispatched_at) == (
        None, None, None, None)
    assert labelled.client.asked == ["S0", "S1", "S2"]
    assert await labelled.charged() == ({step.id: 3}, 3 * COST)
    async with session_factory() as s:
        assert await s.get(ServiceHealth, Service.AZURE_OPENAI) is None, "no sign of an outage"
    assert await send(labelled, broker) == 0
    assert await sweep(labelled) == 0

    await batch.resume()
    labelled.client.before = lambda heading: None
    assert await send(labelled, broker) == 1 and broker.messages == [step.id]
    done = await labelled.label()
    assert (done.id, done.status, done.attempt, done.gaps) == (step.id, "done", 1, None)
    assert labelled.client.asked == ["S0", "S1", "S2", "S3", "S4"]
    assert await labelled.charged() == ({step.id: 5}, 5 * COST)
    assert len(await labelled.steps("semantic")) == 1
    assert (await batch.totals())[1] == 5 * COST
    await labelled.deliver("chunks")
    assert await batch.status() == "finished"


@pytest.fixture
async def scanned(session_factory: Any, store: Any, postgres_url: str) -> Scanned:
    return await Scanned(session_factory, store, postgres_url).create()


async def test_what_azure_has_read_is_collected_during_a_pause(
    scanned: Scanned, new_batch
) -> None:
    """It is paid for, and Azure keeps it for a day. Nothing after it starts."""
    batch = await new_batch(scanned, running=True)
    scanned.azure.on_collect = raising(Killed())
    await scanned.killed()
    await batch.pause()
    scanned.azure.on_collect = nothing
    assert await scanned.read() == "done" and scanned.azure.submits == 1
    assert await scanned.statuses() == [
        ("ocr", "failed"), ("ocr", "done"), ("after", "queued")]
    await scanned.deliver("after")
    assert scanned.stages["after"].calls == 0


async def test_no_pdf_is_sent_during_a_pause(scanned: Scanned, new_batch) -> None:
    batch = await new_batch(scanned, running=True)
    await batch.pause()
    assert await scanned.read() == "queued"
    assert scanned.azure.submits == 0 and await scanned.operations() == []


async def test_a_held_report_does_not_wait_for_a_service_that_is_away(
    labelled: Labelled, new_batch, session_factory
) -> None:
    """Nor does the time in the Batch count once it starts."""
    rules = BreakerRules()
    batch = await new_batch(labelled, running=True)
    await labelled.deliver("ast")
    await batch.pause()
    await labelled.set_step("semantic", created_at=ago(2 * DAY), available_at=ago(2 * DAY))
    async with session_factory() as s:
        await HealthRepository(s, rules).failed(
            Service.AZURE_OPENAI, retry_after=3600, error="down")
        row = await s.get(ServiceHealth, Service.AZURE_OPENAI)
        assert row is not None
        row.unavailable_since = ago(2 * DAY)
        await s.commit()
    assert await stop_waiting_steps(labelled.sf, labelled.resolver, rules) == 0
    await batch.resume()
    assert await stop_waiting_steps(labelled.sf, labelled.resolver, rules) == 0
    assert (await labelled.steps("semantic"))[-1].status == "queued"


# --- everyday uploads first -------------------------------------------------------------------


async def test_an_ordinary_upload_goes_before_batch_steps(
    new_report, new_batch, broker: Broker
) -> None:
    first, second = [await new_report(request=None) for _ in range(2)]
    await new_batch(first, second, running=True)
    assert await send(first, broker) == 1, "one of the two places stays free"
    [of_batch] = broker.messages
    everyday = await new_report()
    assert await send(first, broker) == 1
    assert broker.messages[1:] == [(await everyday.steps("a"))[0].id]
    await start(everyday)

    later = await new_report()
    running = first if (await first.steps("a"))[0].id == of_batch else second
    await running.deliver("a")
    assert await send(first, broker) == 1
    assert broker.messages[2:] == [(await later.steps("a"))[0].id], "though it came last"


async def test_a_batch_step_is_not_claimed_beyond_its_share(new_report, new_batch) -> None:
    """More messages may wait in the broker than are to run at once."""
    first, second = [await new_report(request=None) for _ in range(2)]
    await new_batch(first, second, running=True)
    await start(first)
    assert await second.deliver("a", running_limit=2) == ()
    assert await second.statuses() == [("a", "queued")]
    everyday = await new_report()
    assert len(await everyday.deliver("a", running_limit=2)) == 2


async def test_batches_have_a_share_of_each_lane(new_report, new_batch) -> None:
    """One of the two places, and only the Batch's steps in the same lane take it."""
    busy, report = [await new_report(request=None) for _ in range(2)]
    await new_batch(busy, report, running=True)
    lanes = Lanes(split=True)
    await busy.set_step("a", stage_name="chunks", status="running", started_at=ago(5),
                        heartbeat_at=ago(1))
    assert await report.deliver("a", lanes=lanes) == ()
    assert await report.statuses() == [("a", "queued")]
    await busy.set_step("chunks", stage_name="semantic")
    assert await report.deliver("a", lanes=Lanes()) == (), "without lanes it is one share"
    assert len(await report.deliver("a", lanes=lanes)) == 2


async def test_a_batch_goes_report_by_report(new_report, new_batch, broker: Broker) -> None:
    """Paused halfway, it leaves Reports that are finished, not many that were only read."""
    first, second = [await new_report(request=None) for _ in range(2)]
    batch = await new_batch(first)
    await batch.add(second)
    await batch.start()
    await first.set_step("a", available_at=ago(60))
    await second.set_step("a", available_at=ago(3600))

    async def sent() -> str:
        """The one step that is sent now, by its Report and name."""
        assert await send(first, broker) == 1
        [name] = [f"{which}.{step.stage_name}"
                  for which, report in (("first", first), ("second", second))
                  for step in await report.steps() if step.id == broker.messages[-1]]
        return name

    assert await sent() == "first.a", "it was added first, though it is due for less long"
    await first.deliver("a")
    following = await sent()
    assert following in ("first.b", "first.c"), "before the other Report is even begun"
    other = {"first.b": "c", "first.c": "b"}[following]
    await first.deliver(following[-1])

    await first.set_step(other, available_at=ago(-3600))
    assert await sent() == "second.a", "a Report that waits for an attempt holds up no other"
    await second.deliver("a")
    await first.set_step(other, available_at=ago(0))
    assert await sent() == f"first.{other}"


async def test_a_batch_step_nobody_claims_keeps_no_other_out(
    new_report, new_batch, broker: Broker
) -> None:
    first, second = [await new_report(request=None) for _ in range(2)]
    batch = await new_batch(first)
    await batch.add(second)
    await batch.start()
    resend = DispatchLimits().resend_after_seconds
    await first.set_step("a", dispatched_at=ago(1.5 * resend))
    assert await send(first, broker) == 1
    [of_first], [of_second] = await first.steps("a"), await second.steps("a")
    assert broker.messages == [of_second.id]

    await second.set_step("a", dispatched_at=None)
    await first.set_step("a", dispatched_at=ago(2.5 * resend))
    assert await send(first, broker) == 1
    assert broker.messages[1:] == [of_first.id], "nor does it wait for all others to end"


# --- what a Batch makes --------------------------------------------------------------------


async def test_a_held_report_only_fills_what_is_missing(new_report, new_batch) -> None:
    """`c` stopped. What is finished is not made again for a newer version."""
    report = await new_report()
    report.stages["c"].during = failing(FailureKind.UNAVAILABLE)
    await finish(report)
    assert await report.outcome() == "stopped"
    failed = report.stages["c"].calls
    for stage in report.stages.values():
        stage.version = 2

    batch = await new_batch(report)
    run = await report.run()
    assert run.plan == ["c", "d"] and run.batch_id == batch.id
    assert run.requested_by == batch.owner_id

    async def work() -> None: ...

    report.stages["c"].during = work
    await batch.start()
    await finish(report)
    assert await report.outcome() == "complete"
    assert [s.calls for s in report.stages.values()] == [1, 1, failed + 1, 1]


async def test_gaps_are_filled_in_a_batch(labelled: Labelled, new_batch) -> None:
    await labelled.request("ast")
    await labelled.deliver("ast")
    labelled.client.before = at("S1", raising(from_openai(400)))
    assert (await labelled.label()).gaps == {"sections": ["S1"]}
    await labelled.deliver("chunks")
    assert await labelled.outcome() == "with_gaps"
    labelled.client.before, labelled.client.asked = (lambda heading: None), []

    batch = await new_batch(labelled, running=True)
    assert (await labelled.label()).gaps is None
    assert labelled.client.asked == ["S1"], "the other answers are kept"
    await labelled.deliver("chunks")
    assert labelled.stages["chunks"].calls == 2, "it follows what was filled"
    assert await labelled.outcome() == "complete" and labelled.ast.calls == 1
    assert await batch.status() == "finished"


async def test_a_gap_is_left_if_the_prompt_has_changed_since(
    labelled: Labelled, new_batch
) -> None:
    """Every section would be paid for again: the saved answers belong to the old prompt."""
    await labelled.request("ast")
    await labelled.deliver("ast")
    labelled.client.before = at("S1", raising(from_openai(400)))
    old = await labelled.label()
    await labelled.deliver("chunks")
    labelled.client.before, labelled.client.asked = (lambda heading: None), []
    newer = Prompt(CLASSIFY_PROMPT.name, 2, "another prompt")

    class Registry:
        async def pin(self) -> PinnedVersions:
            return PinnedVersions({newer.name: newer}, {}, frozenset({newer.name}))

    labelled.services["llm_registry"] = Registry()

    batch = await new_batch(labelled, running=True)
    kept = await labelled.label()
    assert (kept.status, kept.gaps, kept.artifact_key, kept.input_hash, kept.stage_version) == (
        "done", {"sections": ["S1"]}, old.artifact_key, old.input_hash, old.stage_version)
    assert kept.id != old.id and labelled.client.asked == []
    await labelled.drain()
    assert labelled.stages["chunks"].calls == 1, "its input is the same"
    assert await labelled.outcome() == "with_gaps" and await batch.status() == "finished"

    await labelled.request("semantic")
    assert (await labelled.label()).gaps is None
    assert labelled.client.asked == ["S0", "S1", "S2", "S3", "S4"], "asked for by a person"


async def test_a_complete_or_busy_report_is_refused_with_the_reason(
    new_report, new_batch
) -> None:
    complete, busy = [await new_report() for _ in range(2)]
    await complete.drain()
    held, batched, new = [await new_report(request=None) for _ in range(3)]
    await new_batch(held, name="Another")
    batch = await new_batch(batched)
    nobody = Report(new.sf, new.store, new.database_url)

    added = await batch.add(complete, busy, held, batched, nobody, new)
    assert added.doc_ids == (new.id,)
    assert {r.doc_id: r.reason for r in added.refused} == {
        complete.id: "Nothing is missing in the Report.",
        busy.id: "The Report is being processed.",
        held.id: 'The Report is in the Batch "Another", which holds it back.',
        batched.id: "The Report is in this Batch already.",
        nobody.id: "There is no such Report."}
    assert await busy.statuses() == [("a", "queued")]


@pytest.mark.parametrize("paused", [False, True])
async def test_a_request_for_a_held_report_starts_nothing(
    new_report, new_batch, paused: bool
) -> None:
    report = await new_report(request=None)
    batch = await new_batch(report, running=paused)
    if paused:
        await batch.pause()
    before = await report.statuses()
    with pytest.raises(HeldByBatch, match="Ten banks"):
        await report.request("a")
    assert await report.statuses() == before
    await (batch.resume if paused else batch.start)()
    await report.request("a")
    assert await report.statuses() == before, "it joins what the Batch has queued"


async def test_others_do_not_spend_a_running_batch_s_money(
    labelled: Labelled, new_batch
) -> None:
    await new_batch(labelled, running=True)
    await labelled.deliver("ast")
    await labelled.request("semantic")  # the Batch is to make it anyway
    assert (await labelled.label()).status == "done"
    before = await labelled.statuses()
    with pytest.raises(HeldByBatch, match="is running"):
        await labelled.request("semantic")
    assert await labelled.statuses() == before
    await labelled.request("chunks")  # free
    await labelled.drain()
    assert len(labelled.client.asked) == 5 and await labelled.outcome() == "complete"


async def test_the_only_report_leaves_as_the_batch_starts(new_report, new_batch) -> None:
    """Whoever is second sees what the first did."""
    report = await new_report(request=None)
    batch = await new_batch(report)
    async with batch.sf() as s:
        await service.remove_report(s, batch.id, report.id)
        starting = asyncio.create_task(batch.start())
        await asyncio.sleep(1)
        assert not starting.done(), "it waits for the Batch"
        await s.commit()
    with pytest.raises(BatchRefused, match="no Report"):
        await starting

    await batch.add(report)
    async with batch.sf() as s:
        await service.start_batch(s, batch.id)
        leaving = asyncio.create_task(batch.remove(report))
        await asyncio.sleep(1)
        assert not leaving.done()
        await s.commit()
    with pytest.raises(BatchRefused, match="is running"):
        await leaving
    assert await report.statuses() == [("a", "queued")]


async def test_a_draft_outlives_its_last_report(new_report, new_batch) -> None:
    report, another = [await new_report(request=None) for _ in range(2)]
    batch = await new_batch(report)
    async with batch.sf() as s:
        await DocumentRepository(s).delete(report.id)
        await s.commit()
    assert await batch.status() == "draft"
    with pytest.raises(BatchRefused, match="no Report"):
        await batch.start()
    await batch.add(another)
    await batch.start()


async def test_a_report_leaves_a_draft(new_report, new_batch) -> None:
    report, other = [await new_report(request=None) for _ in range(2)]
    batch = await new_batch(report, other)
    await batch.remove(report)
    assert await report.statuses() == []
    assert [r.doc_id for r in await batch.reports()] == [other.id]
    with pytest.raises(service.NoSuchReport):
        await batch.remove(report)
    await report.request("a")
    await report.drain()
    assert await report.outcome() == "complete" and await batch.status() == "draft"


# --- how it ends --------------------------------------------------------------------------


async def test_a_stopped_report_does_not_stop_the_batch(new_report, new_batch) -> None:
    bad, good = [await new_report(request=None) for _ in range(2)]
    bad.stages["a"].during = failing(FailureKind.UNAVAILABLE)
    batch = await new_batch(bad, good, running=True)
    await finish(bad)
    assert await bad.outcome() == "stopped" and await batch.status() == "running"
    assert (await batch.totals())[0] == {"stopped": 1, None: 1}
    await finish(good)
    assert await batch.status() == "finished"
    assert (await batch.totals())[0] == {"stopped": 1, "complete": 1}
    assert {r.doc_id: r.failures for r in await batch.reports()} == {
        bad.id: (("a", "unavailable"),), good.id: ()}


async def test_the_last_two_reports_end_at_the_same_moment(new_report, new_batch) -> None:
    """Each waits for the Batch's row in its own thread, not on this loop."""
    both = [await new_report(request=None) for _ in range(2)]
    batch = await new_batch(*both, running=True)
    for report in both:
        await finish_up_to_d(report)
    await asyncio.gather(*(report.deliver("d") for report in both))
    assert [await report.outcome() for report in both] == ["complete"] * 2
    assert await batch.status() == "finished"


async def test_a_report_added_while_the_last_one_ends_keeps_the_batch_going(
    new_report, new_batch
) -> None:
    last, more = [await new_report(request=None) for _ in range(2)]
    batch = await new_batch(last, running=True)
    await finish_up_to_d(last)
    async with batch.sf() as s:
        added = await service.add_reports(
            s, more.resolver, batch.id, [more.id], requested_by=batch.owner_id)
        assert added.doc_ids == (more.id,)
        ending = asyncio.create_task(last.deliver("d"))
        await asyncio.sleep(1)
        assert not ending.done(), "it waits for the Batch"
        await s.commit()
    await ending
    assert await last.outcome() == "complete" and await batch.status() == "running"
    await more.drain()
    assert await batch.status() == "finished"


async def test_a_report_added_again_counts_once(new_report, new_batch) -> None:
    """It stopped while the Batch went on with another."""
    again, other = [await new_report(request=None) for _ in range(2)]
    again.stages["a"].during = failing(FailureKind.UNAVAILABLE)
    batch = await new_batch(again, other, running=True)
    await finish(again)

    async def work() -> None: ...

    again.stages["a"].during = work
    assert (await batch.add(again)).doc_ids == (again.id,)
    assert (await batch.totals())[0] == {None: 2}
    await finish(again)
    assert (await batch.totals())[0] == {None: 1, "complete": 1}
    assert {(r.doc_id, r.outcome, r.failures) for r in await batch.reports()} == {
        (again.id, "complete", ()), (other.id, None, ())}


async def test_deleting_a_report_keeps_what_it_cost(new_report, new_batch) -> None:
    gone, kept = [await new_report(request=None) for _ in range(2)]
    batch = await new_batch(gone, kept, running=True)
    await gone.deliver("a")
    async with batch.sf() as s:
        await StepRepository(s).add_cost((await gone.run()).id, Decimal("7.5"))
        await s.commit()
    _, spent = await batch.totals()
    assert spent >= Decimal("7.5")

    await finish(kept)
    assert await batch.status() == "running"
    async with batch.sf() as s:
        before = (await BatchRepository(s).totals([batch.id]))[batch.id].spent_inr
        await DocumentRepository(s).delete(gone.id)
        await s.commit()
    assert await batch.status() == "finished", "nothing is left to wait for"
    assert await batch.totals() == ({"cancelled": 1, "complete": 1}, before)
    assert {(r.doc_id, r.outcome) for r in await batch.reports()} == {
        (None, "cancelled"), (kept.id, "complete")}


async def test_a_rollback_sets_what_a_batch_held_back_apart(
    new_report, new_batch, session_factory
) -> None:
    """The release before would start all of it, and pay."""
    everyday, held, running = (
        await new_report(), await new_report(request=None), await new_report(request=None))
    draft, other = await new_batch(held), await new_batch(running, running=True)
    async with session_factory() as s:
        closed = await close_open_steps(s, everyday.resolver)
        await s.commit()
    assert closed.held == {held.id: ["a"]}
    assert closed.restart == {everyday.id: ["a"], running.id: ["a"]}
    assert [await b.status() for b in (draft, other)] == ["finished", "finished"]
    async with session_factory() as s:
        assert await s.scalar(select(func.count()).select_from(StageRun).where(
            StageRun.processing_run_id.is_not(None), StageRun.status == "queued")) == 0


# --- the routes ---------------------------------------------------------------------------

BATCHES = "/api/v1/batches"


@pytest.fixture
async def admin(invitee, session_factory) -> tuple[str, str]:
    async with session_factory() as s:
        users = UserRepository(s)
        user = await users.get_by_email(invitee[0])
        assert user is not None
        await users.set_admin(user.id, admin=True)
        await s.commit()
    return invitee


async def create_batch(client: Any, **body: object) -> dict[str, Any]:
    r = await client.post(
        BATCHES, json={"name": "Ten banks", "spending_limit_inr": 500, **body})
    assert r.status_code == 201, r.text
    return r.json()


async def test_a_batch_upload_skips_the_daily_limit_and_needs_an_admin(
    make_client, admin, another_invitee, started, session_factory,
    monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FDI_RATE_LIMIT_UPLOADS_PER_DAY", "1")
    async with make_client(admin) as client:
        company = await create_company(client)
        batch = await create_batch(client)
        for _ in range(2):
            r = await upload(client, company["id"], batch_id=batch["id"])
            assert r.status_code == 201, r.text
            assert (r.json()["created"], r.json()["ingestion_started"]) == (True, False)
        assert (await upload(client, company["id"])).status_code == 201
        assert (await upload(client, company["id"])).status_code == 429
        r = await upload(client, company["id"], batch_id=batch["id"])
        assert r.status_code == 201, r.text
        seen = (await client.get(f"{BATCHES}/{batch['id']}")).json()
        assert seen["status"] == "draft" and seen["outcomes"]["unfinished"] == 3
        assert r.json()["report"]["doc_id"] in {x["doc_id"] for x in seen["reports"]}
        assert (await upload(client, company["id"], batch_id="none")).status_code == 404
    assert {stage for _, stage in await started.steps()} == {"ocr"}

    name = f"{uuid.uuid4()}.pdf"
    async with make_client(another_invitee) as client:
        r = await upload(client, company["id"], filename=name, batch_id=batch["id"])
    assert r.status_code == 403
    async with session_factory() as s:
        assert name not in [d.filename for d in await RegistryRepository(s).list_documents()]


async def test_an_ordinary_request_on_a_held_run_names_the_batch(
    make_client, admin, started
) -> None:
    async with make_client(admin) as client:
        company = await create_company(client)
        batch = await create_batch(client, name="Banks of 2025")
        r = await upload(client, company["id"], batch_id=batch["id"])
        doc_id = r.json()["report"]["doc_id"]
        r = await client.post(f"/docs/{doc_id}/reprocess?from=ocr")
        shown = (await client.get(f"/api/v1/reports/{doc_id}/processing")).json()
        retried = await client.post(f"/api/v1/reports/{doc_id}/processing/retry")
    assert r.status_code == 409
    assert r.json()["detail"] == (
        'The Report is part of the Batch "Banks of 2025", which has not started')
    assert shown["message"] == 'Waiting for the Batch "Banks of 2025" to start'
    assert retried.status_code == 409 and retried.json()["reason"] == "in_batch"
    assert "Banks of 2025" in retried.json()["detail"]


async def test_an_upload_says_whether_it_is_in_the_batch_and_read_now(
    make_client, admin, started, session_factory
) -> None:
    async def into(batch: str | None, body: bytes) -> tuple[int, bool, bool, str | None]:
        form = {"batch_id": batch} if batch else {}
        r = await upload(client, company["id"], body, **form)
        seen = r.json()
        return r.status_code, seen["created"], seen["ingestion_started"], seen["batch_refused"]

    async with make_client(admin) as client:
        company = await create_company(client)
        draft, running = [(await create_batch(client))["id"] for _ in range(2)]
        one, two, three, four = pdf(), pdf(), pdf(), pdf()
        assert await into(running, one) == (201, True, False, None)
        assert (await client.post(f"{BATCHES}/{running}/start")).status_code == 200
        assert await into(running, two) == (201, True, True, None)
        assert await into(running, two) == (
            200, False, False, "The Report is in this Batch already.")
        assert await into(None, three) == (201, True, True, None)
        assert await into(running, three) == (
            200, False, False, "The Report is being processed.")

        r = await upload(client, company["id"], four, batch_id=draft)
        doc_id = r.json()["report"]["doc_id"]
        assert (await client.delete(f"{BATCHES}/{draft}/reports/{doc_id}")).status_code == 204
        assert await into(None, four) == (200, False, False, None)
        assert await into(running, four) == (200, False, True, None)
        seen = (await client.get(f"{BATCHES}/{running}")).json()
    async with session_factory() as s:
        [added] = await s.scalars(select(AuditEventRow).where(
            AuditEventRow.action == "batch.reports_added", AuditEventRow.subject_id == running))
    assert (added.subject_type, added.details["doc_ids"]) == ("processing_batch", [doc_id])
    assert len(seen["reports"]) == 3 and doc_id in {x["doc_id"] for x in seen["reports"]}


async def test_the_company_of_a_held_report_is_corrected_later(
    make_client, admin, started, session_factory
) -> None:
    """Its figures would have to be stored anew, and nothing of it runs now."""
    async with make_client(admin) as client:
        company, other = [await create_company(client) for _ in range(2)]
        batch = await create_batch(client)
        r = await upload(client, company["id"], batch_id=batch["id"])
        doc_id = r.json()["report"]["doc_id"]
        async with session_factory() as s:
            registry, run_id = RegistryRepository(s), str(uuid.uuid4())
            await registry.start_run(run_id, doc_id, "fog_reason", 1, "hash", "")
            await registry.finish_run(run_id, "hash", "artifacts/none.json")
            await s.commit()
        r = await client.put(f"/api/v1/reports/{doc_id}/company", json={"company_id": other["id"]})
        assert r.status_code == 409 and "Ten banks" in r.json()["detail"]
        report = (await client.get(f"/api/v1/reports/{doc_id}")).json()
        assert report["company_id"] == company["id"], "nothing is changed by halves"


async def test_a_batch_from_its_creation_to_its_resumption(make_client, admin, started) -> None:
    async with make_client(admin) as client:
        for body in ({"name": " ", "spending_limit_inr": 5}, {"name": "x"},
                     {"name": "x", "spending_limit_inr": 0}):
            assert (await client.post(BATCHES, json=body)).status_code == 422
        batch = await create_batch(client)
        assert (batch["status"], batch["spent_inr"], batch["reports"]) == ("draft", 0, [])
        one = f"{BATCHES}/{batch['id']}"
        assert (await client.post(f"{one}/start")).status_code == 409
        assert (await client.patch(one, json={})).status_code == 422
        r = await client.patch(one, json={"spending_limit_inr": 250.5})
        assert (r.json()["name"], r.json()["spending_limit_inr"]) == ("Ten banks", 250.5)

        company = await create_company(client)
        uploads = [(await upload(client, company["id"], **form)).json()["report"]["doc_id"]
                   for form in ({"batch_id": batch["id"]}, {})]
        r = await client.post(f"{one}/reports", json={"doc_ids": uploads})
        assert r.status_code == 409 and {x["doc_id"] for x in r.json()["refused"]} == set(uploads)
        assert "The Report is being processed." in r.json()["detail"]

        r = await client.post(f"{one}/start")
        assert (r.status_code, r.json()["status"]) == (200, "running")
        assert (await client.delete(f"{one}/reports/{uploads[0]}")).status_code == 409
        r = await client.post(f"{one}/pause")
        assert (r.json()["status"], r.json()["pause_reason"]) == ("paused", "person")
        assert (await client.post(f"{one}/pause")).status_code == 409
        assert (await client.post(f"{one}/resume")).json()["status"] == "running"
        listed = (await client.get(BATCHES, params={"limit": 1})).json()
        assert listed["batches"][0]["id"] == batch["id"] and listed["total"] >= 1
        assert "reports" not in listed["batches"][0]


async def test_reports_are_added_to_and_taken_from_a_draft(
    make_client, admin, started, session_factory
) -> None:
    doc_id = str(uuid.uuid4())
    async with session_factory() as s:
        await RegistryRepository(s).create_document(doc_id)
        await s.commit()
    async with make_client(admin) as client:
        one = f"{BATCHES}/{(await create_batch(client))['id']}"
        r = await client.post(f"{one}/reports", json={"doc_ids": [doc_id, "nobody"]})
        assert r.status_code == 200, r.text
        assert r.json() == {"added": [doc_id], "refused": [
            {"doc_id": "nobody", "reason": "There is no such Report."}]}
        assert (await client.delete(f"{one}/reports/{doc_id}")).status_code == 204
        assert (await client.delete(f"{one}/reports/{doc_id}")).status_code == 404
        assert (await client.get(one)).json()["reports"] == []


async def test_a_batch_s_reports_come_in_pages(
    make_client, admin, started, session_factory
) -> None:
    """In the order they were added. `outcomes` counts them all."""
    doc_ids = [str(uuid.uuid4()) for _ in range(3)]
    async with session_factory() as s:
        for doc_id in doc_ids:
            await RegistryRepository(s).create_document(doc_id)
        await s.commit()
    async with make_client(admin) as client:
        one = f"{BATCHES}/{(await create_batch(client))['id']}"
        for doc_id in doc_ids:
            r = await client.post(f"{one}/reports", json={"doc_ids": [doc_id]})
            assert r.status_code == 200, r.text
        for page, shown in (({}, doc_ids), ({"limit": 2}, doc_ids[:2]),
                            ({"limit": 2, "offset": 2}, doc_ids[2:]), ({"offset": 3}, [])):
            batch = (await client.get(one, params=page)).json()
            assert [r["doc_id"] for r in batch["reports"]] == shown
            assert batch["outcomes"]["unfinished"] == 3
        for page in ({"limit": 0}, {"limit": 101}, {"offset": -1}):
            assert (await client.get(one, params=page)).status_code == 422


async def test_batches_are_for_admins(make_client, invitee) -> None:
    async with make_client(invitee) as client:
        one = f"{BATCHES}/some"
        for method, url, body in (
            ("POST", BATCHES, {"name": "x", "spending_limit_inr": 1}), ("GET", BATCHES, None),
            ("GET", one, None), ("PATCH", one, {"name": "x"}), ("POST", f"{one}/start", None),
            ("POST", f"{one}/pause", None), ("POST", f"{one}/resume", None),
            ("POST", f"{one}/reports", {"doc_ids": ["x"]}), ("DELETE", f"{one}/reports/x", None),
            ("POST", f"{one}/reports/x/retry", None),
        ):
            r = await client.request(method, url, json=body)
            assert r.status_code == 403, (method, url, r.text)
