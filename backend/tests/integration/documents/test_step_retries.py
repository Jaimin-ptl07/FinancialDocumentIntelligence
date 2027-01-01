"""What follows a failed step, on Postgres and MinIO (E2 spec §5): the next attempt is a
row that is due later, each kind of failure has its own number of them, a stopped step
holds up only what needs it, and a stored result that has gone is made again once.

The rules are also covered without a database, in tests/unit/documents/test_failures.py,
test_lost_results.py and test_processing_service.py."""

import asyncio
import uuid
from collections.abc import Awaitable, Callable

import pytest
import sqlalchemy
from sqlalchemy import func

from fdi.modules.documents import (
    DagResolver,
    DispatchLimits,
    FailureKind,
    StepFailure,
    close_open_steps,
    dispatch_due,
    sweep_lost_steps,
)
from fdi.modules.documents.models import StageRun
from fdi.modules.documents.pipeline.registry import StageRegistry
from fdi.modules.documents.repositories.steps import StepRepository
from fdi.modules.documents.services.dispatching import postpone_step
from tests.integration.documents.test_dispatching import Broker, ago
from tests.integration.documents.test_leased_steps import Report, Stage

pytestmark = pytest.mark.integration


class Processed(Report):
    """ocr -> ast -> semantic -> chunks(ast, semantic) -> index, and facts(ast)."""

    def __init__(self, session_factory, store, database_url: str) -> None:
        super().__init__(session_factory, store, database_url)
        self.stages = {s.name: s for s in (
            Stage("ocr"), Stage("ast", "ocr"), Stage("semantic", "ast"),
            Stage("chunks", "ast", "semantic"), Stage("index", "chunks"),
            Stage("facts", "ast"))}
        self.registry = StageRegistry()
        for stage in self.stages.values():
            self.registry.register(stage)
        self.resolver = DagResolver(self.registry.all())

    async def finish_all(self) -> None:
        """Deliver every step to the end, without the waits between attempts."""
        for _ in range(60):
            queued = [name for name, status in await self.statuses() if status == "queued"]
            if not queued:
                return
            for name in queued:
                await self.retry_now(name)
                await self.deliver(name)
        raise AssertionError(f"it goes on for ever: {await self.statuses()}")

    async def lose(self, stage: str) -> None:
        """Its stored result disappears from MinIO."""
        key = [s.artifact_key for s in await self.steps(stage) if s.status == "done"][-1]
        await asyncio.to_thread(self.store._client.remove_object, self.store._bucket, key)
        assert not await self.store.exists(key)

    def calls(self, *stages: str) -> list[int]:
        return [self.stages[s].calls for s in stages]

    async def ends(self, stage: str) -> list[str | None]:
        """How each attempt ended: its kind of failure, or "done"."""
        return [s.error_kind or s.status for s in await self.steps(stage)]


@pytest.fixture(autouse=True)
async def _nothing_left_open(session_factory) -> None:
    """The limit counts every Report in the database, and other tests share it."""
    async with session_factory() as s:
        await close_open_steps(s)
        await s.commit()


@pytest.fixture
async def report(session_factory, store, postgres_url) -> Report:
    """a -> b, c -> d(b, c), asked for."""
    report = await Report(session_factory, store, postgres_url).create()
    await report.request("a")
    return report


@pytest.fixture
async def processed(session_factory, store, postgres_url) -> Processed:
    return await Processed(session_factory, store, postgres_url).create()  # type: ignore[return-value]


def failing(kind: FailureKind) -> Callable[[], Awaitable[None]]:
    async def fail() -> None:
        raise StepFailure(kind, f"{kind.value} on purpose")
    return fail


def wait_of(step: StageRun) -> float:
    assert step.available_at is not None
    return (step.available_at - step.created_at).total_seconds()


async def lose_worker(report: Report, stage: str) -> None:
    """A worker claims the queued step, and is never heard of again."""
    await report.retry_now(stage)
    step = (await report.steps(stage))[-1]
    async with report.sf() as s:
        assert await StepRepository(s).claim(step.id, str(uuid.uuid4())) is not None
        await s.commit()
    await report.set_step(stage, heartbeat_at=ago(121))
    async with report.sf() as s:
        assert await sweep_lost_steps(s, 120, resolver=report.resolver) == 1
        await s.commit()


# --- waiting ------------------------------------------------------------------------


async def test_the_next_attempt_is_a_row_that_is_due_later(report: Report) -> None:
    """Nothing waits for it but the row: the worker is free, and no message is sent."""
    report.stages["a"].during = failing(FailureKind.UNAVAILABLE)
    assert await report.deliver("a") == ()
    first, second = await report.steps("a")
    assert (first.status, first.error_kind) == ("failed", "unavailable")
    assert first.error == "unavailable on purpose"
    assert (second.status, second.attempt, second.dispatched_at) == ("queued", 2, None)
    assert 14 < wait_of(second) < 31
    assert await report.outcome() is None

    broker = Broker()
    assert await dispatch_due(
        report.sf, broker, DispatchLimits(), resolver=report.resolver) == 0
    assert await report.deliver("a") == (), "a message that comes early does nothing"
    assert report.stages["a"].calls == 1

    await report.retry_now("a")
    assert await dispatch_due(
        report.sf, broker, DispatchLimits(), resolver=report.resolver) == 1
    assert broker.messages == [second.id]


async def test_a_step_that_is_out_of_attempts_says_why_it_stopped(report: Report) -> None:
    report.stages["a"].during = failing(FailureKind.UNAVAILABLE)
    for _ in range(5):
        await report.retry_now("a")
        await report.deliver("a")
    steps = await report.steps("a")
    assert [(s.attempt, s.error_kind) for s in steps] == [
        (n, "unavailable") for n in range(1, 6)]
    assert await report.outcome() == "stopped"
    assert (await report.run()).gaps == {
        "a": {"stopped": "unavailable"}, "b": {"not_made": True},
        "c": {"not_made": True}, "d": {"not_made": True}}


@pytest.mark.parametrize(("earlier", "shortest", "longest"), [
    (0, 15, 30), (1, 60, 120), (2, 240, 480), (3, 450, 900)])
async def test_each_wait_is_between_half_its_ceiling_and_all_of_it(
    report: Report, earlier: int, shortest: int, longest: int
) -> None:
    report.stages["a"].during = failing(FailureKind.UNAVAILABLE)
    for _ in range(earlier + 1):
        await report.retry_now("a")
        await report.deliver("a")
    assert shortest - 1 < wait_of((await report.steps("a"))[-1]) < longest + 1


async def test_a_wait_the_service_asked_for_is_kept(report: Report) -> None:
    async def busy() -> None:
        raise StepFailure(FailureKind.RATE_LIMITED, "busy", retry_after=300)

    report.stages["a"].during = busy
    await report.deliver("a")
    assert 299 < wait_of((await report.steps("a"))[-1]) < 301


async def test_what_is_refused_is_not_tried_again(report: Report) -> None:
    report.stages["a"].during = failing(FailureKind.REFUSED)
    await report.deliver("a")
    assert [(s.status, s.error_kind) for s in await report.steps()] == [("failed", "refused")]
    assert await report.outcome() == "stopped"


@pytest.mark.parametrize("state", ["40P01", "40001", "23505", "55P03"])
async def test_a_transaction_that_was_in_the_way_is_not_the_steps_fault(
    report: Report, state: str
) -> None:
    """As the driver really raises it. Two first `facts` steps, say, add the same
    Concepts."""
    async def clash() -> None:
        async with report.sf() as s:
            await s.execute(sqlalchemy.text(
                f"DO $$ BEGIN RAISE EXCEPTION 'x' USING ERRCODE = '{state}'; END $$"))

    report.stages["a"].during = clash
    await report.deliver("a")
    assert [(s.status, s.error_kind) for s in await report.steps("a")] == [
        ("failed", "unavailable"), ("queued", None)]


# --- counting ----------------------------------------------------------------------------


async def test_each_kind_of_failure_has_attempts_of_its_own(report: Report) -> None:
    """Four outages do not use up what a lost worker may still have."""
    report.stages["a"].during = failing(FailureKind.UNAVAILABLE)
    for _ in range(4):
        await report.retry_now("a")
        await report.deliver("a")
    await lose_worker(report, "a")
    last = (await report.steps("a"))[-1]
    assert (last.status, last.attempt) == ("queued", 6)
    assert 14 < wait_of(last) < 31, "its first wait for this reason"
    await report.retry_now("a")
    await report.deliver("a")
    assert [s.error_kind for s in await report.steps("a")] == [
        *["unavailable"] * 4, "worker_lost", "unavailable"]
    assert await report.outcome() == "stopped"


async def test_a_step_that_fails_in_every_way_ends_too(report: Report) -> None:
    kinds = [FailureKind.UNAVAILABLE, FailureKind.RATE_LIMITED, FailureKind.RESOURCE] * 3
    made = 0
    for kind in kinds:
        if (await report.steps("a"))[-1].status != "queued":
            break
        report.stages["a"].during = failing(kind)
        await report.retry_now("a")
        await report.deliver("a")
        made += 1
    assert made == 8
    assert await report.outcome() == "stopped"


async def test_a_step_asked_for_again_while_it_failed_starts_afresh(report: Report) -> None:
    async def asked_again() -> None:
        await report.request("a")
        raise StepFailure(FailureKind.REFUSED, "no")

    report.stages["a"].during = asked_again
    [due] = await report.deliver("a")
    first, second = await report.steps("a")
    assert (second.id, second.status, second.attempt) == (due, "queued", 1)
    assert wait_of(second) < 1


# --- an explicit request --------------------------------------------------------------------


async def test_a_request_makes_a_waiting_retry_due_and_counts_afresh(report: Report) -> None:
    report.stages["a"].during = failing(FailureKind.CODE_ERROR)
    await report.deliver("a")
    await report.request("a")
    waiting = (await report.steps("a"))[-1]
    assert (waiting.status, waiting.attempt) == ("queued", 1)
    await report.deliver("a")  # no `retry_now`: it is due
    assert [(s.attempt, s.status) for s in await report.steps("a")] == [
        (1, "failed"), (1, "failed"), (2, "queued")]


async def test_a_request_makes_a_step_that_could_not_start_due(report: Report) -> None:
    [step] = await report.steps("a")
    async with report.sf() as s:
        assert await postpone_step(s, step.id, "no MinIO")
        await s.commit()
    assert await report.deliver("a") == () and await report.statuses() == [("a", "queued")]
    await report.request("a")
    assert len(await report.deliver("a")) == 2


async def test_a_request_leaves_a_step_that_is_due_already_as_it_is(report: Report) -> None:
    """Its message may be on the way: a second one would take a place for nothing."""
    await dispatch_due(report.sf, Broker(), DispatchLimits(), resolver=report.resolver)
    await report.request("a")
    [step] = await report.steps("a")
    assert step.dispatched_at is not None


# --- what a stopped step does to the rest -----------------------------------------------------


async def test_a_stopped_step_stops_only_what_needs_it(report: Report) -> None:
    await report.deliver("a")
    report.stages["b"].during = failing(FailureKind.REFUSED)
    await report.deliver("b")
    assert await report.outcome() is None
    await report.deliver("c")
    assert dict(await report.statuses()) == {"a": "done", "b": "failed", "c": "done"}
    assert await report.outcome() == "stopped"
    assert (await report.run()).gaps == {
        "b": {"stopped": "refused"}, "d": {"not_made": True}}


@pytest.mark.parametrize(("stops", "outcome"), [
    (["index"], "with_gaps"), (["facts"], "with_gaps"), (["semantic"], "with_gaps"),
    (["index", "facts"], "stopped"), (["ocr"], "stopped")])
async def test_a_report_with_search_or_figures_has_gaps_and_did_not_stop(
    processed: Processed, stops: list[str], outcome: str
) -> None:
    for stage in stops:
        processed.stages[stage].during = failing(FailureKind.REFUSED)
    await processed.request("ocr")
    await processed.finish_all()
    assert await processed.outcome() == outcome
    gaps = (await processed.run()).gaps
    assert gaps is not None
    assert {name for name, gap in gaps.items() if "stopped" in gap} == set(stops)  # type: ignore[operator]


# --- a result that has gone ---------------------------------------------------------------------


async def test_a_lost_result_is_made_again_and_the_run_completes(processed: Processed) -> None:
    await processed.request("ocr")
    await processed.finish_all()
    await processed.lose("ast")
    await processed.lose("facts")
    await processed.request("facts")
    await processed.finish_all()
    assert await processed.ends("facts") == ["done", "missing_input", "done"]
    assert processed.calls("ocr", "ast", "semantic") == [1, 2, 1]
    assert await processed.outcome() == "complete"


async def test_a_result_that_goes_again_stops_the_step(processed: Processed) -> None:
    """Once in a run. The step that was made again has succeeded meanwhile."""
    await processed.request("ocr")
    await processed.finish_all()
    await processed.lose("ast")
    await processed.lose("facts")
    await processed.request("facts")
    await processed.deliver("facts")
    await processed.deliver("ast")
    await processed.lose("ast")
    await processed.finish_all()
    assert processed.calls("ast") == [2]
    assert await processed.ends("facts") == ["done", "missing_input", "missing_input"]
    assert (await processed.run()).gaps == {"facts": {"stopped": "missing_input"}}

    await processed.request("ast")  # an admin may always ask
    await processed.finish_all()
    assert await processed.outcome() == "complete"


@pytest.mark.parametrize(("lost", "stage"), [("ocr", "ast"), ("semantic", "chunks")])
async def test_a_result_that_cost_money_is_not_made_again(
    processed: Processed, lost: str, stage: str
) -> None:
    await processed.request("ocr")
    await processed.finish_all()
    await processed.lose(lost)
    await processed.lose(stage)
    await processed.request(stage)
    await processed.finish_all()
    assert processed.calls("ocr", "semantic") == [1, 1]
    assert await processed.ends(stage) == ["done", "missing_input"]
    assert await processed.outcome() == "with_gaps"


async def test_a_paid_step_whose_own_result_is_gone_too_is_not_paid_again(
    processed: Processed,
) -> None:
    await processed.request("ocr")
    await processed.finish_all()
    for stage in ("ast", "facts", "semantic"):
        await processed.lose(stage)
    await processed.request("facts")
    await processed.finish_all()
    assert processed.calls("ocr", "ast", "semantic") == [1, 2, 1]
    assert (await processed.ends("facts"))[-1] == "done"
    assert (await processed.ends("semantic"))[-1] == "missing_input"

    await processed.request("semantic")
    await processed.finish_all()
    assert processed.calls("semantic") == [2]
    assert await processed.outcome() == "complete"


# --- an input that is out of date ------------------------------------------------------


async def test_a_step_waits_until_what_it_needs_is_made_again(report: Report) -> None:
    """`d` was queued although `b` has not seen the new `a`. It is not at fault, and uses
    no attempt."""
    await report.drain()
    await report.request("a")
    await report.deliver("a")
    await report.deliver("c")
    run = await report.run()
    async with report.sf() as s:
        await StepRepository(s).queue_step(run_id=run.id, doc_id=report.id, stage="d")
        await s.execute(sqlalchemy.delete(StageRun).where(
            StageRun.doc_id == report.id, StageRun.stage_name == "b",
            StageRun.status == "queued"))  # lost
        await s.commit()
    assert len(await report.deliver("d")) == 1
    assert (await report.steps("d"))[-1].error_kind == "outdated_input"
    assert (await report.statuses())[-1] == ("b", "queued")
    await report.drain()
    assert [(s.attempt, s.error_kind or s.status) for s in await report.steps("d")] == [
        (1, "done"), (1, "outdated_input"), (1, "done")]
    assert await report.outcome() == "complete"


def test_the_database_has_room_for_every_kind() -> None:
    longest = StageRun.__table__.c.error_kind.type.length  # type: ignore[attr-defined]
    assert all(len(kind) <= longest for kind in FailureKind)


async def test_the_database_counts_the_wait(report: Report) -> None:
    """Not the worker, whose clock may be wrong."""
    report.stages["a"].during = failing(FailureKind.UNAVAILABLE)
    await report.deliver("a")
    async with report.sf() as s:
        ahead = await s.scalar(sqlalchemy.select(
            StageRun.available_at - func.clock_timestamp()).where(
                StageRun.doc_id == report.id, StageRun.status == "queued"))
    assert ahead is not None and 0 < ahead.total_seconds() <= 30
