"""Requesting and settling Processing runs on a real Postgres (E2 spec §4.1, §4.2).

`Report` plays the worker: it marks queued steps running, done or failed by hand, so
a test decides the order. Nothing here publishes or executes a step."""

import asyncio
import uuid
from datetime import timedelta

import pytest
import sqlalchemy
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from fdi.infrastructure.db.engine import make_session_factory
from fdi.modules.documents import (
    DagResolver,
    DocumentRepository,
    RegistryRepository,
    RequestedRun,
    StageContext,
    request_processing,
)
from fdi.modules.documents.models import ProcessingRun, StageRun
from fdi.modules.documents.repositories.steps import StepRepository
from fdi.modules.documents.services.processing import settle_run

pytestmark = pytest.mark.integration


class _S:
    version = 1

    def __init__(self, name: str, *deps: str) -> None:
        self.name, self.deps = name, deps

    async def run(self, ctx: StageContext) -> object:
        return {}


# a -> b, c -> d(b, c)
RESOLVER = DagResolver({s.name: s for s in (
    _S("a"), _S("b", "a"), _S("c", "a"), _S("d", "b", "c"))})


@pytest.fixture
def session_factory(migrated_engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return make_session_factory(migrated_engine)


class Report:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self.sf = session_factory
        self.id = str(uuid.uuid4())

    async def create(self) -> "Report":
        async with self.sf() as s:
            await RegistryRepository(s).create_document(self.id)
            await s.execute(sqlalchemy.text(
                "UPDATE document SET filename = 'report.pdf' WHERE id = :id"), {"id": self.id})
            await s.commit()
        return self

    async def request(self, from_stage: str, **kwargs: str) -> RequestedRun:
        async with self.sf() as s:
            requested = await request_processing(
                s, RESOLVER, doc_id=self.id, from_stage=from_stage, **kwargs)
            await s.commit()
        return requested

    async def settle(self, run_id: str) -> tuple[str, ...]:
        async with self.sf() as s:
            queued = await settle_run(s, RESOLVER, run_id)
            await s.commit()
        return queued

    async def steps(self, stage: str | None = None) -> list[StageRun]:
        query = select(StageRun).where(StageRun.doc_id == self.id).order_by(StageRun.created_at)
        if stage is not None:
            query = query.where(StageRun.stage_name == stage)
        async with self.sf() as s:
            return list(await s.scalars(query))

    async def statuses(self) -> list[tuple[str, str]]:
        return [(step.stage_name, step.status) for step in await self.steps()]

    async def runs(self) -> list[ProcessingRun]:
        async with self.sf() as s:
            return list(await s.scalars(
                select(ProcessingRun).where(ProcessingRun.doc_id == self.id)
                .order_by(ProcessingRun.requested_at)))

    async def _set(self, step: StageRun, **values: object) -> None:
        async with self.sf() as s:
            await s.execute(sqlalchemy.update(StageRun).where(StageRun.id == step.id)
                            .values(**values))
            await s.commit()

    async def start(self, stage: str) -> StageRun:
        step = (await self.steps(stage))[-1]
        assert step.status == "queued"
        await self._set(step, status="running", started_at=func.clock_timestamp())
        return step

    async def finish(self, stage: str, output: str = "v1", **values: object) -> None:
        step = (await self.steps(stage))[-1]
        assert step.status == "running"
        await self._set(step, status="done", output_hash=output, artifact_key=f"k/{stage}/{output}",
                        updated_at=func.clock_timestamp(), **values)

    async def fail(self, stage: str) -> None:
        await self._set((await self.steps(stage))[-1], status="failed", error="boom")

    async def do(self, stage: str, output: str = "v1") -> None:
        await self.start(stage)
        await self.finish(stage, output)

    async def process(self) -> str:
        """Processed from the first step to the last, in one finished run."""
        run_id = (await self.request("a")).run_id
        for stage in "abcd":
            await self.do(stage)
            await self.settle(run_id)
        assert (await self.runs())[-1].outcome == "complete"
        return run_id


@pytest.fixture
async def report(session_factory: async_sessionmaker[AsyncSession]) -> Report:
    return await Report(session_factory).create()


async def test_a_request_creates_one_run_and_one_queued_step(report: Report) -> None:
    requested = await report.request("a", correlation_id="corr-1")

    assert requested.created
    [run] = await report.runs()
    assert (run.id, run.from_stage, run.plan) == (requested.run_id, "a", ["a", "b", "c", "d"])
    assert run.requested_steps == []
    assert (run.filename, run.correlation_id) == ("report.pdf", "corr-1")
    assert (run.finished_at, run.outcome, run.cost_inr) == (None, None, 0)
    [step] = await report.steps()
    assert (step.id,) == requested.step_ids
    assert (step.processing_run_id, step.stage_name, step.status) == (run.id, "a", "queued")
    assert (step.attempt, step.rerun_requested, step.correlation_id) == (1, False, "corr-1")
    assert (step.input_hash, step.stage_version, step.started_at) == (None, None, None)
    assert step.available_at is not None


async def test_a_second_request_joins_the_open_run(report: Report) -> None:
    first = await report.request("a")
    second = await report.request("a")
    assert second == RequestedRun(first.run_id, created=False, step_ids=())
    assert await report.statuses() == [("a", "queued")]


async def test_concurrent_requests_create_one_run(report: Report) -> None:
    requests = await asyncio.gather(*(report.request("a") for _ in range(5)))
    assert len({r.run_id for r in requests}) == 1
    assert [r.created for r in requests].count(True) == 1
    assert await report.statuses() == [("a", "queued")]


async def test_a_request_waits_for_one_that_has_not_committed(report: Report) -> None:
    async with report.sf() as s:
        first = await request_processing(s, RESOLVER, doc_id=report.id, from_stage="a")
        other = asyncio.create_task(report.request("a"))
        await asyncio.sleep(0.5)
        assert not other.done()
        await s.commit()
    assert await other == RequestedRun(first.run_id, created=False, step_ids=())


async def test_the_database_allows_one_open_run_and_one_open_step(report: Report) -> None:
    """The second line of defence, for a writer that did not take the lock."""
    run_id = (await report.request("a")).run_id
    with pytest.raises(sqlalchemy.exc.IntegrityError, match="uq_processing_run_open"):
        async with report.sf() as s:
            await StepRepository(s).create_run(
                doc_id=report.id, filename=None, from_stage="a", plan=["a"])
    with pytest.raises(sqlalchemy.exc.IntegrityError, match="uq_stage_run_open"):
        async with report.sf() as s:
            await StepRepository(s).queue_step(run_id=run_id, doc_id=report.id, stage="a")


async def test_rows_of_the_earlier_version_do_not_collide_with_a_queued_step(
    report: Report,
) -> None:
    await report.request("a")
    async with report.sf() as s:
        for _ in range(2):
            await RegistryRepository(s).start_run(
                str(uuid.uuid4()), report.id, "a", 1, "ih", None)
        await s.commit()


async def test_a_request_for_a_running_step_runs_it_once_more(report: Report) -> None:
    run_id = (await report.request("a")).run_id
    await report.start("a")

    assert (await report.request("a")).step_ids == ()
    assert [s.rerun_requested for s in await report.steps("a")] == [True]

    await report.finish("a")
    assert len(await report.settle(run_id)) == 1, "b and c wait for the second run of a"
    assert await report.statuses() == [("a", "done"), ("a", "queued")]

    await report.do("a")
    await report.settle(run_id)
    assert await report.statuses() == [
        ("a", "done"), ("a", "done"), ("b", "queued"), ("c", "queued")]


async def test_a_step_that_failed_after_being_asked_for_again_runs_again(
    report: Report,
) -> None:
    run_id = (await report.request("a")).run_id
    await report.start("a")
    await report.request("a")
    await report.fail("a")
    assert len(await report.settle(run_id)) == 1
    assert await report.statuses() == [("a", "failed"), ("a", "queued")]
    await report.start("a")
    await report.fail("a")
    assert await report.settle(run_id) == (), "one request, one more attempt"
    assert (await report.runs())[0].outcome == "stopped"


async def test_a_waiting_request_survives_the_failure_of_what_it_waited_for(
    report: Report,
) -> None:
    await report.process()
    run_id = (await report.request("c")).run_id
    await report.start("c")
    assert await report.request("d") == RequestedRun(run_id, created=False, step_ids=())
    assert (await report.runs())[-1].requested_steps == ["d"]

    await report.fail("c")
    assert len(await report.settle(run_id)) == 1
    run = (await report.runs())[-1]
    assert (run.outcome, run.requested_steps) == (None, [])
    await report.do("d", "v2")
    await report.settle(run_id)
    assert (await report.runs())[-1].outcome == "stopped", "c did fail"


async def test_settling_queues_a_fan_in_once(report: Report) -> None:
    run_id = (await report.request("a")).run_id
    await report.do("a")
    assert len(await report.settle(run_id)) == 2
    assert await report.settle(run_id) == ()
    await report.do("b")
    assert await report.settle(run_id) == ()
    await report.do("c")
    queued = await asyncio.gather(report.settle(run_id), report.settle(run_id))
    assert sorted(map(len, queued)) == [0, 1]
    assert [s.stage_name for s in await report.steps() if s.status == "queued"] == ["d"]


async def test_settling_closes_a_run_with_nothing_ready_or_open(report: Report) -> None:
    run_id = await report.process()
    [run] = await report.runs()
    assert run.id == run_id and run.finished_at is not None and run.gaps is None
    assert await report.settle(run_id) == (), "a closed run stays closed"


async def test_a_failed_step_stops_what_needs_it_only(report: Report) -> None:
    run_id = (await report.request("a")).run_id
    await report.do("a")
    await report.settle(run_id)
    await report.start("b")
    await report.fail("b")
    assert await report.settle(run_id) == ()
    assert (await report.runs())[0].outcome is None, "c is still owed"
    await report.do("c")
    await report.settle(run_id)
    assert (await report.runs())[0].outcome == "stopped"
    assert "d" not in dict(await report.statuses())


async def test_a_failed_step_is_tried_again_when_its_input_was_made_again(
    report: Report,
) -> None:
    run_id = (await report.request("a")).run_id
    await report.do("a")
    await report.settle(run_id)
    await report.start("b")
    await report.fail("b")
    await report.request("a")
    await report.do("c")
    await report.do("a", "v2")
    await report.settle(run_id)
    assert [s.status for s in await report.steps("b")] == ["failed", "queued"]


async def test_gaps_are_named_by_step_when_the_run_closes(report: Report) -> None:
    await report.process()
    run_id = (await report.request("d")).run_id
    await report.start("d")
    await report.finish("d", gaps={"note": "bad \x00 text"})
    await report.settle(run_id)
    run = (await report.runs())[-1]
    assert (run.outcome, run.gaps) == ("with_gaps", {"d": {"note": "bad \x00 text"}})


async def test_a_settled_step_runs_again_when_asked_for(report: Report) -> None:
    earlier = await report.process()
    requested = await report.request("b", retry_of=earlier)
    assert requested.created and len(requested.step_ids) == 1
    run = (await report.runs())[-1]
    assert (run.plan, run.retry_of) == (["b", "d"], earlier)
    assert (await report.steps())[-1].stage_name == "b"


async def test_a_request_repairs_what_its_step_needs_first(report: Report) -> None:
    """`b` failed after `a` changed. Asking for `d` rebuilds `b`; `d` waits for it
    instead of also running on the old one."""
    await report.process()
    run_id = (await report.request("a")).run_id
    await report.do("a", "v2")
    await report.settle(run_id)
    await report.do("c", "v2")
    await report.start("b")
    await report.fail("b")
    await report.settle(run_id)

    requested = await report.request("d")
    assert requested.created
    assert [s.stage_name for s in await report.steps() if s.status == "queued"] == ["b"]
    await report.do("b", "v2")
    await report.settle(requested.run_id)
    await report.do("d", "v2")
    await report.settle(requested.run_id)
    assert (await report.runs())[-1].outcome == "complete"


async def test_a_step_joining_an_open_run_widens_its_plan(report: Report) -> None:
    await report.process()
    first = await report.request("b")
    second = await report.request("c")
    assert (second.run_id, second.created, len(second.step_ids)) == (first.run_id, False, 1)
    assert (await report.runs())[-1].plan == ["b", "c", "d"]


async def test_a_step_without_any_input_is_queued_so_its_failure_is_visible(
    report: Report,
) -> None:
    """The first step is never repaired (it is OCR, which is paid for). Queueing
    nothing would leave a run that says nothing."""
    assert len((await report.request("b")).step_ids) == 1
    assert await report.statuses() == [("b", "queued")]


async def test_unknown_reports_and_steps_are_refused(report: Report) -> None:
    with pytest.raises(ValueError, match="unknown stage"):
        await report.request("nope")
    async with report.sf() as s:
        with pytest.raises(ValueError, match="no document"):
            await request_processing(s, RESOLVER, doc_id=str(uuid.uuid4()), from_stage="a")
    assert await report.runs() == []


async def test_a_request_rolled_back_by_its_caller_leaves_nothing(report: Report) -> None:
    async with report.sf() as s:
        await request_processing(s, RESOLVER, doc_id=report.id, from_stage="a")
        await s.rollback()
    assert await report.runs() == [] and await report.steps() == []


async def test_the_run_outlives_its_deleted_report(report: Report) -> None:
    run_id = (await report.request("a")).run_id
    async with report.sf() as s:
        await DocumentRepository(s).delete(report.id)
        await s.commit()
    await report.settle(run_id)
    async with report.sf() as s:
        run = await StepRepository(s).get_run(run_id)
    assert run is not None
    assert (run.doc_id, run.filename, run.outcome) == (None, "report.pdf", "cancelled")


async def test_a_delayed_step_is_available_later_by_the_database_clock(report: Report) -> None:
    async with report.sf() as s:
        repo = StepRepository(s)
        run = await repo.create_run(doc_id=report.id, filename=None, from_stage="a", plan=["a"])
        await repo.queue_step(run_id=run.id, doc_id=report.id, stage="a",
                              attempt=2, delay_seconds=30)
        await s.commit()
    [step] = await report.steps()
    assert step.attempt == 2 and step.available_at is not None
    wait = step.available_at - step.created_at
    assert timedelta(seconds=30) <= wait < timedelta(seconds=31)


async def test_history_counts_from_the_start_of_a_step_not_its_request(report: Report) -> None:
    await report.request("a")
    await asyncio.sleep(0.05)
    await report.do("a")
    async with report.sf() as s:
        await RegistryRepository(s).start_run(r := str(uuid.uuid4()), report.id, "b", 1, "ih", None)
        await RegistryRepository(s).finish_run(r, "v1", "k/b/v1")
        await s.commit()
        history = await RegistryRepository(s).completed_history(report.id)
    [leased], [legacy] = await report.steps("a"), await report.steps("b")
    assert leased.started_at is not None and leased.started_at > leased.created_at
    assert history["a"][0].began_at == leased.started_at
    assert history["b"][0].began_at == legacy.created_at, "rows from before leases"


async def test_the_latest_result_is_the_one_that_started_last(report: Report) -> None:
    """A step queued before a run of the earlier version, but started after it."""
    await report.request("a")
    async with report.sf() as s:
        await RegistryRepository(s).start_run(r := str(uuid.uuid4()), report.id, "a", 1, "ih", None)
        await RegistryRepository(s).finish_run(r, "old", "k/a/old")
        await s.commit()
    async with report.sf() as s:
        await s.execute(sqlalchemy.update(StageRun)
                        .where(StageRun.doc_id == report.id, StageRun.status == "queued")
                        .values(status="done", output_hash="new", artifact_key="k/a/new",
                                started_at=func.clock_timestamp(),
                                updated_at=func.clock_timestamp()))
        await s.commit()
        repo = RegistryRepository(s)
        assert (await repo.completed_history(report.id))["a"][-1].output_hash == "new"
        latest = await repo.latest_completed_run(report.id, "a")
        facts = await repo.runs_for_document(report.id)
    assert latest is not None and latest.output_hash == "new"
    assert facts["a"].output_hash == "new"
