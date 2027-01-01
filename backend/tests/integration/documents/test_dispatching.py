"""Sending and recovering steps on a real Postgres (E2 spec §4.4): the locks, the
database's clock, and several dispatchers at once. What is chosen, and what a broker that
is down leaves behind, is also in tests/unit/documents/test_dispatching.py."""

import asyncio
import time
import uuid
from collections.abc import Callable
from datetime import timedelta

import pytest
from sqlalchemy import delete, func, select, text, update

from fdi.modules.documents import (
    BreakerRules,
    DispatchLimits,
    DocumentRepository,
    RegistryRepository,
    StepDispatcher,
    close_open_steps,
    dispatch_due,
    repair_runs,
    request_processing,
    sweep_lost_steps,
)
from fdi.modules.documents.domain.lanes import Lanes
from fdi.modules.documents.models import Document, ProcessingRun, StageRun
from fdi.modules.documents.repositories.dispatch import DispatchRepository
from fdi.modules.documents.repositories.steps import StepRepository
from fdi.modules.documents.services.dispatching import postpone_step
from fdi.modules.jobs import LeaseLost
from tests.integration.documents.test_leased_steps import Report

pytestmark = pytest.mark.integration


class Broker:
    """Takes messages; `on_publish` is what happens while it takes one."""

    def __init__(self) -> None:
        self.messages: list[str] = []
        self.queues: list[str] = []
        self.up = True
        self.on_publish: Callable[[str], None] = lambda step_id: None

    def apply_async(self, args, kwargs, *, queue: str, time_limit: int) -> None:
        if not self.up:
            raise ConnectionRefusedError("no broker")
        self.on_publish(args[0])
        self.messages.append(args[0])
        self.queues.append(queue)


def ago(seconds: float):
    return func.clock_timestamp() - timedelta(seconds=seconds)


@pytest.fixture
def broker() -> Broker:
    return Broker()


@pytest.fixture(autouse=True)
async def _nothing_left_open(session_factory) -> None:
    """The limit counts every Report in the database, and other tests share it."""
    async with session_factory() as s:
        await close_open_steps(s)
        await s.commit()


@pytest.fixture
def new_report(session_factory, store, postgres_url):
    async def create(*, request: str | None = "a") -> Report:
        report = await Report(session_factory, store, postgres_url).create()
        if request is not None:
            await report.request(request)
        return report

    return create


@pytest.fixture
async def report(new_report) -> Report:
    return await new_report()


async def send(report: Report, broker: Broker, limits: DispatchLimits | None = None) -> int:
    return await dispatch_due(report.sf, broker, limits or DispatchLimits(),
                              resolver=report.resolver)


async def sweep(report: Report, *, lease_seconds: int = 120, **limits: object) -> int:
    async with report.sf() as s:
        swept = await sweep_lost_steps(
            s, lease_seconds, resolver=report.resolver,
            limits=DispatchLimits(**limits))  # type: ignore[arg-type]
        await s.commit()
    return swept


async def start(report: Report, stage: str = "a") -> str:
    """A worker claims the step and is never heard of again."""
    token = str(uuid.uuid4())
    step = (await report.steps(stage))[-1]
    async with report.sf() as s:
        assert await StepRepository(s).claim(step.id, token) is not None
        await s.commit()
    return token


async def attempts(report: Report, stage: str = "a") -> list[tuple[int, str, str | None]]:
    return [(s.attempt, s.status, s.error_kind) for s in await report.steps(stage)]


# --- uploading ------------------------------------------------------------------


async def test_an_upload_and_its_first_step_commit_together(
    make_client, invitee, session_factory, broker: Broker, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fdi.workers.tasks import run_step_task
    from tests.integration.companies.test_company_filings_api import create_company, upload

    def no_broker(*_: object, **__: object) -> None:
        raise ConnectionRefusedError("no broker")

    async with make_client(invitee) as client:
        monkeypatch.setattr(run_step_task, "apply_async", no_broker)
        company = await create_company(client)
        r = await upload(client, company["id"])
    assert r.status_code == 201, r.text
    assert r.json()["ingestion_started"] is True
    doc_id = r.json()["report"]["doc_id"]

    async with session_factory() as s:
        [step] = await s.scalars(select(StageRun).where(StageRun.doc_id == doc_id))
        run = await s.get(ProcessingRun, step.processing_run_id)
    assert (step.stage_name, step.status, step.dispatched_at) == ("ocr", "queued", None)
    assert run is not None and run.requested_by is not None and run.outcome is None

    assert await dispatch_due(session_factory, broker, DispatchLimits()) == 1  # the relay
    assert broker.messages == [step.id]


async def test_an_upload_that_fails_leaves_no_report_behind(
    make_client, invitee, session_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fdi.modules.companies.routers import companies
    from tests.integration.companies.test_company_filings_api import create_company, upload

    async def fail(*_: object, **__: object) -> None:
        raise RuntimeError("before the commit")

    monkeypatch.setattr(companies, "request_processing", fail)
    name = f"{uuid.uuid4()}.pdf"
    async with make_client(invitee) as client:
        company = await create_company(client)
        with pytest.raises(RuntimeError, match="before the commit"):
            await upload(client, company["id"], filename=name)
    async with session_factory() as s:
        documents = await RegistryRepository(s).list_documents()
    assert name not in [d.filename for d in documents]


# --- sending --------------------------------------------------------------------


async def test_no_more_than_the_limit_is_in_flight(new_report, broker: Broker) -> None:
    reports = {}
    for _ in range(10):
        r = await new_report()
        reports[(await r.steps("a"))[0].id] = r
    any_report = next(iter(reports.values()))

    assert await send(any_report, broker) == 2
    assert broker.messages == list(reports)[:2], "the oldest first"
    assert await send(any_report, broker) == 0, "both are on their way to a worker"
    first = reports[broker.messages[0]]
    await start(first)
    assert await send(any_report, broker) == 0, "one runs, one is on its way"
    await first.set_step("a", status="failed")
    assert await send(any_report, broker) == 1
    assert broker.messages == list(reports)[:3]


async def test_two_dispatchers_do_not_exceed_the_limit(new_report, broker: Broker) -> None:
    reports = [await new_report() for _ in range(6)]
    broker.on_publish = lambda _: time.sleep(0.2)
    sent = await asyncio.gather(*(send(reports[0], broker) for _ in range(4)))
    assert sorted(sent) == [0, 0, 0, 2]
    assert len(set(broker.messages)) == 2


async def test_an_unclaimed_message_is_sent_again_after_five_minutes(
    report: Report, broker: Broker
) -> None:
    assert await send(report, broker) == 1
    await report.set_step("a", dispatched_at=ago(295))
    assert await send(report, broker) == 0
    await report.set_step("a", dispatched_at=ago(301))
    assert await send(report, broker) == 1
    assert await send(report, broker) == 0, "its second message counts from now"
    assert len(broker.messages) == 2


async def test_steps_no_worker_can_claim_do_not_keep_the_others_out(
    new_report, broker: Broker
) -> None:
    stuck = [await new_report() for _ in range(2)]
    assert await send(stuck[0], broker) == 2
    fresh = [await new_report() for _ in range(2)]
    for r in stuck:
        await r.set_step("a", dispatched_at=ago(301))
    for r in fresh:
        await r.set_step("a", available_at=ago(302))
    broker.messages.clear()
    assert await send(stuck[0], broker) == 2
    assert set(broker.messages) == {(await r.steps("a"))[0].id for r in fresh}


async def test_a_step_is_not_sent_before_its_time(report: Report, broker: Broker) -> None:
    await report.set_step("a", available_at=ago(-30))
    assert await send(report, broker) == 0
    await report.set_step("a", available_at=ago(0))
    assert await send(report, broker) == 1


async def test_a_step_behind_another_is_sent_when_that_has_finished(
    report: Report, broker: Broker
) -> None:
    """`d` was sent, then `c` is asked for again. The worker that gets `d` leaves it."""
    for stage in "abc":
        await report.deliver(stage)
    assert await send(report, broker) == 1
    await report.request("c")
    assert await report.deliver("d") == ()
    assert await send(report, broker) == 1
    steps = {s.id: s.stage_name for s in await report.steps()}
    assert [steps[m] for m in broker.messages] == ["d", "c"]
    await report.deliver("c")
    assert await send(report, broker) == 1, "at once, not after the resend time"
    assert steps[broker.messages[-1]] == "d"


async def test_a_worker_faster_than_the_stamp_waits_for_it(
    report: Report, broker: Broker
) -> None:
    """The message is delivered while the dispatcher has not committed yet."""
    loop, deliveries = asyncio.get_running_loop(), []

    def deliver_at_once(_: str) -> None:
        deliveries.append(asyncio.run_coroutine_threadsafe(report.deliver("a"), loop))
        time.sleep(0.5)
        assert not deliveries[0].done()

    broker.on_publish = deliver_at_once
    assert await send(report, broker) == 1
    assert len(await asyncio.wrap_future(deliveries[0])) == 2
    step = (await report.steps("a"))[0]
    assert step.status == "done" and step.dispatched_at is not None
    assert report.stages["a"].calls == 1


async def test_a_message_whose_stamp_was_lost_is_sent_again_and_runs_once(
    report: Report, broker: Broker, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def lose_it(self: object, ids: object) -> None:
        raise ConnectionError("before the commit")

    with monkeypatch.context() as m:
        m.setattr(DispatchRepository, "mark_sent", lose_it)
        with pytest.raises(ConnectionError):
            await send(report, broker)
    assert await send(report, broker) == 1
    assert len(broker.messages) == 2
    results = await asyncio.gather(report.deliver("a"), report.deliver("a"))
    assert sorted(map(len, results)) == [0, 2]
    assert report.stages["a"].calls == 1


async def test_a_dispatcher_waiting_for_a_frozen_one_gives_up(
    report: Report, broker: Broker, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fdi.modules.documents.repositories import dispatch

    monkeypatch.setattr(dispatch, "LANE_WAIT", "200ms")
    async with report.sf() as frozen:
        await DispatchRepository(frozen).lock_dispatch("celery")
        flush = StepDispatcher(report.sf, broker, DispatchLimits(), report.resolver,
                               database_url=report.database_url).flush
        await asyncio.wait_for(flush(), 5)
        await asyncio.wait_for(flush(wait=True), 5)
        assert broker.messages == []
    await flush()
    assert len(broker.messages) == 1


async def test_messages_left_by_an_outage_do_not_run_more_steps_than_the_limit(
    new_report, broker: Broker
) -> None:
    """While the workers are away two more steps are sent every five minutes, and every
    message stays good. Two workers that came back ran four steps at once."""
    reports = [await new_report() for _ in range(6)]
    for r in reports:  # due since before the first of them was sent
        await r.set_step("a", available_at=ago(1000))
    for n in range(3):
        assert await send(reports[0], broker) == 2
        for r in reports[:2 * (n + 1)]:
            await r.set_step("a", dispatched_at=ago(301))
    assert len(set(broker.messages)) == 6

    running = peak = 0

    async def work() -> None:
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(2)
        running -= 1

    for r in reports:
        r.stages["a"].during = work
    results = await asyncio.gather(*(r.deliver("a", running_limit=2) for r in reports))
    assert peak == 2
    assert sorted(map(len, results)) == [0, 0, 0, 0, 2, 2]
    refused = [r for r in reports if (await r.steps("a"))[0].status == "queued"]
    assert [(await r.steps("a"))[0].dispatched_at for r in refused] == [None] * 4

    broker.messages.clear()
    assert await send(reports[0], broker) == 2, "at once, not after the resend time"
    assert set(broker.messages) <= {(await r.steps("a"))[0].id for r in refused}


async def test_a_step_is_refused_only_by_the_steps_at_work_in_its_own_lane(new_report) -> None:
    for _ in range(2):
        busy = await new_report()
        await busy.set_step("a", stage_name="semantic", status="running", started_at=ago(5),
                            heartbeat_at=ago(1))
    report = await new_report()
    assert await report.deliver("a", lanes=Lanes()) == (), "one lane, and it is full"
    assert len(await report.deliver("a", lanes=Lanes(split=True))) == 2
    async with report.sf() as s:
        counted = [await StepRepository(s).count_running(lane)
                   for lanes in (Lanes(), Lanes(split=True)) for lane in lanes.all()]
    assert counted == [2, 2, 0]


async def test_changing_the_setting_while_steps_are_queued_sends_each_of_them_once(
    new_report, broker: Broker
) -> None:
    """On and off again: what went to the other queue counts in its lane, and what was
    lost with one is sent again to the queue that is read now."""
    no_breakers = BreakerRules(enabled=False)  # what other tests left is not looked at
    split = DispatchLimits(lanes=Lanes(split=True), breakers=no_breakers)
    one = DispatchLimits(breakers=no_breakers)
    reports = [await new_report() for _ in range(6)]
    for n, report in enumerate(reports):
        await report.set_step("a", stage_name="ocr" if n < 3 else "chunks",
                              available_at=ago(100 - n))

    async def dispatch(limits: DispatchLimits) -> int:
        return await dispatch_due(reports[0].sf, broker, limits)  # every step there is

    assert await dispatch(one) == 2, "two of the three `ocr`"
    assert await dispatch(split) == 2, "`ocr` is full, the others have places of their own"
    assert await dispatch(one) == 0
    assert len(set(broker.messages)) == 4
    assert broker.queues == ["celery"] * 2 + ["fdi.steps"] * 2

    async with reports[0].sf() as s:
        await s.execute(update(StageRun).where(StageRun.id.in_(broker.messages))
                        .values(dispatched_at=ago(301)))
        await s.commit()
    assert await dispatch(one) == 2
    assert set(broker.messages[4:]) <= set(broker.messages[:4])
    assert broker.queues[4:] == ["celery"] * 2


@pytest.mark.parametrize("lanes", [(Lanes(), Lanes(split=True)), (Lanes(split=True), Lanes())])
async def test_dispatchers_with_and_without_lanes_wait_for_each_other(
    new_report, broker: Broker, lanes: tuple[Lanes, Lanes]
) -> None:
    """The second starts while the first is publishing. Going on at once, it would not see
    what the first has sent."""
    first, second = (DispatchLimits(lanes=of, breakers=BreakerRules(enabled=False))
                     for of in lanes)
    reports = [await new_report() for _ in range(3)]
    for report in reports:
        await report.set_step("a", stage_name="ocr")
    loop, waiting, waited = asyncio.get_running_loop(), [], []

    def meanwhile(_: str) -> None:
        if not waiting:
            waiting.append(asyncio.run_coroutine_threadsafe(
                dispatch_due(reports[0].sf, broker, second), loop))
            time.sleep(1)
            waited.append(not waiting[0].done())

    broker.on_publish = meanwhile
    assert await dispatch_due(reports[0].sf, broker, first) == 2
    assert await asyncio.wait_for(asyncio.wrap_future(waiting[0]), 20) == 0
    assert waited == [True]
    assert len(broker.messages) == len(set(broker.messages)) == 2


async def test_claims_with_and_without_lanes_keep_to_the_limit_together(
    new_report, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Six workers at once, half of them with lanes. Each claim takes a while to commit:
    one that did not wait for it would count too few steps at work."""
    claim = StepRepository.claim

    async def slowly(self: StepRepository, step_id: str, token: str):
        claimed = await claim(self, step_id, token)
        await asyncio.sleep(0.5)
        return claimed

    monkeypatch.setattr(StepRepository, "claim", slowly)
    one, two = Lanes(1), Lanes(split=True, steps=1)
    reports = [await new_report() for _ in range(6)]
    running = refused = 0
    everyone_is_answered = asyncio.Event()

    def answered() -> None:
        if running + refused == len(reports):
            everyone_is_answered.set()

    async def work() -> None:
        nonlocal running
        running += 1
        answered()
        await asyncio.wait_for(everyone_is_answered.wait(), 60)

    async def deliver(n: int, report: Report) -> None:
        nonlocal refused
        report.stages["a"].during = work
        if await report.deliver("a", lanes=two if n % 2 else one) == ():
            refused += 1
            answered()

    await asyncio.gather(*(deliver(n, report) for n, report in enumerate(reports)))
    assert (running, refused) == (1, 5)


async def test_a_claim_does_not_wait_for_a_dispatcher_that_is_publishing(
    new_report, broker: Broker
) -> None:
    """The two use different locks: an upload that publishes must not stop the workers."""
    claimed, sent = await new_report(), await new_report()
    async with sent.sf() as publishing:
        queue = DispatchRepository(publishing)
        await queue.lock_dispatch("celery")
        assert await queue.lock_unsent([(await sent.steps("a"))[0].id], 300)
        assert len(await asyncio.wait_for(claimed.deliver("a", running_limit=2), 20)) == 2


@pytest.mark.parametrize(("due_for", "wait"), [(0, 30), (200, 200), (7200, 900)])
async def test_a_step_that_could_not_start_waits_longer_each_time_and_keeps_its_place(
    report: Report, broker: Broker, due_for: int, wait: int
) -> None:
    assert await send(report, broker) == 1
    # Like a retry, it was queued long before it was due.
    await report.set_step("a", created_at=ago(due_for + 800), available_at=ago(due_for))
    async with report.sf() as s:
        assert await postpone_step(s, (await report.steps("a"))[0].id, "no MinIO")
        await s.commit()
    [step] = await report.steps("a")
    assert (step.status, step.attempt, step.error, step.error_kind, step.dispatched_at) == (
        "queued", 1, "no MinIO", None, None)
    waits = (step.available_at - await report.database_time()).total_seconds()
    assert wait - 10 < waits < wait + 10
    assert await send(report, broker) == 0
    assert await report.deliver("a") == (), "an old message does not start it early"

    await report.set_step("a", available_at=ago(0), owed_since=ago(due_for + wait))
    assert await send(report, broker) == 1
    async with report.sf() as s:
        assert await postpone_step(s, step.id, "no MinIO")
        await s.commit()
    [step] = await report.steps("a")
    waits = (step.available_at - await report.database_time()).total_seconds()
    longer = min(900, max(30, due_for + wait))
    assert longer - 10 < waits < longer + 10, "from when it was first due"

    await report.set_step("a", available_at=ago(0))
    assert await send(report, broker) == 1
    assert len(await report.deliver("a")) == 2
    assert (await report.steps("a"))[0].error is None


async def test_deliveries_of_steps_that_are_gone_or_over_do_nothing(
    report: Report, session_factory
) -> None:
    step_id = (await report.steps("a"))[0].id
    await report.deliver("a")
    assert await report.deliver("a") == (), "it is done"
    async with session_factory() as s:
        await DocumentRepository(s).delete(report.id)
        await s.commit()
    from fdi.modules.documents.pipeline.step import run_step

    assert await run_step(
        step_id, session_factory=report.sf, store=report.store, registry=report.registry,
        resolver=report.resolver, services={}, database_url=report.database_url,
        lease_seconds=120) == ()


# --- the sweep ------------------------------------------------------------------


async def test_a_stale_step_is_failed_and_queued_again(report: Report) -> None:
    await start(report)
    await report.set_step("a", heartbeat_at=ago(115))
    assert await sweep(report) == 0
    await report.set_step("a", heartbeat_at=ago(121))
    async with report.sf() as s:
        assert await sweep_lost_steps(s, 120, resolver=report.resolver) == 1
        assert await attempts(report) == [(1, "running", None)], "one transaction"
        await s.commit()
    assert await attempts(report) == [(1, "failed", "worker_lost"), (2, "queued", None)]
    assert await report.outcome() is None
    await report.retry_now("a")
    await report.drain()
    assert await report.outcome() == "complete"


async def test_a_worker_that_comes_back_after_the_sweep_writes_nothing(report: Report) -> None:
    token = await start(report)
    await report.set_step("a", heartbeat_at=ago(121))
    assert await sweep(report) == 1
    async with report.sf() as s:
        with pytest.raises(LeaseLost):
            await StepRepository(s).renew((await report.steps("a"))[0].id, token)


@pytest.mark.parametrize(("started", "heartbeat", "kind"), [
    (100, 45, "timed_out"),  # its last sign was just before its limit of 60 s
    (100, 80, "worker_lost"),  # long before
    (95, 1, "timed_out"),  # still at work a whole lease after it
])
async def test_a_step_past_its_time_limit_is_timed_out(
    report: Report, started: int, heartbeat: int, kind: str
) -> None:
    await start(report)
    await report.set_step("a", started_at=ago(started), heartbeat_at=ago(heartbeat))
    assert await sweep(report, lease_seconds=30, time_limits={"a": 60}) == 1
    assert await attempts(report) == [(1, "failed", kind), (2, "queued", None)]


async def test_a_step_within_its_time_limit_is_left_alone(report: Report) -> None:
    await start(report)
    await report.set_step("a", started_at=ago(85), heartbeat_at=ago(1))
    assert await sweep(report, lease_seconds=30, time_limits={"a": 60}) == 0
    await report.set_step("a", started_at=ago(3000))
    assert await sweep(report, time_limits={}) == 0
    assert await sweep(report, time_limits={}, default_time_limit=60) == 1


async def test_a_step_that_keeps_crashing_its_worker_stops_after_three_attempts(
    report: Report,
) -> None:
    for _ in range(3):
        await report.retry_now("a")
        await start(report)
        await report.set_step("a", heartbeat_at=ago(121))
        assert await sweep(report) == 1
    assert await attempts(report) == [(n, "failed", "worker_lost") for n in (1, 2, 3)]
    assert await report.outcome() == "stopped"
    assert await sweep(report) == 0


async def test_a_sweep_does_not_wait_for_a_busy_report(new_report) -> None:
    busy, other = await new_report(), await new_report()
    for r in (busy, other):
        await start(r)
        await r.set_step("a", heartbeat_at=ago(121))
    async with busy.sf() as worker:
        await RegistryRepository(worker).lock_document(busy.id)
        assert await asyncio.wait_for(sweep(other), 5) == 1
    assert (await attempts(busy))[-1][1] == "running"
    assert (await attempts(other))[-1][1] == "queued"
    assert await sweep(other) == 1


async def test_two_sweeps_at_once_queue_one_attempt(report: Report) -> None:
    await start(report)
    await report.set_step("a", heartbeat_at=ago(121))
    assert sorted(await asyncio.gather(sweep(report), sweep(report), sweep(report))) == [0, 0, 1]
    assert await attempts(report) == [(1, "failed", "worker_lost"), (2, "queued", None)]


async def test_a_sweep_is_skipped_while_another_is_at_work(report: Report) -> None:
    """Each may hold several Batches, and they could wait for each other."""
    await start(report)
    await report.set_step("a", heartbeat_at=ago(121))
    async with report.sf() as another:
        assert await DispatchRepository(another).try_lock_sweep()
        assert await asyncio.wait_for(sweep(report), 5) == 0
        limit = (await another.execute(text("SHOW idle_in_transaction_session_timeout"))).scalar()
        assert limit == "1min", "a relay that froze does not stop all others for good"
    assert await sweep(report) == 1


# --- the repair check -----------------------------------------------------------


async def test_repair_queues_a_step_that_was_lost(report: Report, session_factory) -> None:
    await report.deliver("a")
    await report.deliver("b")
    async with session_factory() as s:
        await s.execute(delete(StageRun).where(
            StageRun.doc_id == report.id, StageRun.stage_name == "c"))
        await s.commit()
    assert await repair_runs(session_factory, report.resolver) == 1
    assert (await report.statuses())[-1] == ("c", "queued")
    assert await repair_runs(session_factory, report.resolver) == 0
    await report.drain()
    assert await report.outcome() == "complete"


async def test_repair_ignores_reports_without_an_open_run(
    new_report, session_factory
) -> None:
    never_requested = await new_report(request=None)
    finished = await new_report()
    await finished.drain()
    await finished.set_step("d", output_hash="overtaken", status="failed")
    before = await finished.statuses()
    assert await repair_runs(session_factory, finished.resolver) == 0
    assert await never_requested.statuses() == []
    assert await finished.statuses() == before


async def test_repair_closes_the_run_of_a_deleted_report(
    report: Report, session_factory
) -> None:
    """A release from before #223 deleted a Report without closing its run."""
    async with session_factory() as s:
        await s.execute(delete(StageRun).where(StageRun.doc_id == report.id))
        await s.execute(delete(Document).where(Document.id == report.id))
        await s.commit()
        left = (await s.scalars(select(ProcessingRun)
                                .where(ProcessingRun.finished_at.is_(None)))).all()
    assert [run.doc_id for run in left] == [None]
    assert await repair_runs(session_factory, report.resolver) == 1
    async with session_factory() as s:
        open_runs = await s.scalar(select(func.count()).select_from(ProcessingRun)
                                   .where(ProcessingRun.finished_at.is_(None)))
        closed = await s.get(ProcessingRun, left[0].id)
    assert open_runs == 0
    assert closed is not None and closed.outcome == "cancelled"


async def test_closing_everything_names_where_to_start_again(
    report: Report, new_report, session_factory
) -> None:
    """Not the first stage: a result that exists would be made and paid for again if the
    older release has another version, prompt or model for it."""
    await report.deliver("a")
    lost = await new_report()
    await lost.deliver("a")
    async with session_factory() as s:
        await s.execute(delete(StageRun).where(
            StageRun.doc_id == lost.id, StageRun.status == "queued"))
        reports = await close_open_steps(s, report.resolver)
        await s.commit()
    assert reports.restart == {report.id: ["b", "c"], lost.id: ["b", "c"]}


async def test_closing_everything_sets_a_backfill_apart(report: Report, new_report) -> None:
    """Reprocessed in an older release, its one step would bring the paid ones with it."""
    await report.deliver("a")
    await report.deliver("b")
    await report.deliver("c")
    await report.deliver("d")
    async with report.sf() as s:
        await request_processing(s, report.resolver, doc_id=report.id, from_stage="b",
                                 only={"b"})
        await s.commit()
    async with report.sf() as s:
        closed = await close_open_steps(s, report.resolver)
        await s.commit()
    assert (closed.restart, closed.backfill) == ({}, [report.id])
    assert await report.outcome() == "stopped"


# --- old messages, and the way back ---------------------------------------------


async def test_a_legacy_message_becomes_a_request(
    stub_fdi_env: None, new_report, session_factory, postgres_url: str, broker: Broker
) -> None:
    from fdi.workers.tasks import _request_stage_async

    report = await new_report(request=None)
    for _ in range(2):  # the broker may deliver it twice
        await _request_stage_async(report.id, "ping", "c1", db_url=postgres_url, sender=broker)
    [step] = await report.steps()
    assert (step.stage_name, step.status, step.correlation_id) == ("ping", "queued", "c1")
    assert broker.messages == [step.id]

    await _request_stage_async(str(uuid.uuid4()), "ping", "c1", db_url=postgres_url,
                               sender=broker)
    await _request_stage_async(report.id, "no such stage", "c1", db_url=postgres_url,
                               sender=broker)
    assert len(broker.messages) == 1


async def test_closing_everything_for_a_rollback_names_the_unfinished_reports(
    new_report, session_factory
) -> None:
    queued, running, finished = [await new_report() for _ in range(3)]
    await start(running)
    await finished.drain()
    async with session_factory() as s:
        reports = await close_open_steps(s, queued.resolver)
        await s.commit()
    assert reports.restart == {queued.id: ["a"], running.id: ["a"]}
    for r in (queued, running):
        assert await attempts(r) == [(1, "failed", "interrupted")]
        assert await r.outcome() == "stopped"
    assert await finished.outcome() == "complete"
    await queued.request("a")
    await queued.drain()
    assert await queued.outcome() == "complete"
