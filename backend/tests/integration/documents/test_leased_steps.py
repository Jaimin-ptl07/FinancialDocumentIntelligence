"""`run_step` with real leases, threads and locks, on Postgres and MinIO (E2 spec §4.3).

The rules themselves are also covered without a database, in
tests/unit/documents/test_run_step.py and tests/unit/jobs/test_lease_thread.py."""

import asyncio
import threading
import time
import uuid
from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextlib import contextmanager
from datetime import datetime, timedelta
from urllib.parse import urlsplit, urlunsplit

import pytest
import sqlalchemy
from sqlalchemy import func, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.infrastructure.db.bounded import BoundedTransactions
from fdi.infrastructure.db.engine import make_engine, make_session_factory
from fdi.infrastructure.db.errors import connection_failed
from fdi.modules.documents import (
    DagResolver,
    DocumentRepository,
    RegistryRepository,
    StageContext,
    request_processing,
)
from fdi.modules.documents.domain.lanes import Lanes
from fdi.modules.documents.models import ProcessingRun, StageRun
from fdi.modules.documents.pipeline import step as step_module
from fdi.modules.documents.pipeline.registry import StageRegistry
from fdi.modules.documents.pipeline.step import run_step
from fdi.modules.documents.repositories import registry as registry_module
from fdi.modules.documents.repositories.steps import StepRepository
from fdi.modules.jobs import LeaseLost, LeaseThread
from fdi.modules.usage.models import LlmUsageEvent
from fdi.shared.llm.call import Operation, Prompt
from fdi.shared.llm.pricing import LlmCallUsage
from tests.harness.faults import TcpProxy

pytestmark = pytest.mark.integration

META = Prompt("test", 1, "a test prompt").meta(Operation.SEMANTIC_CLASSIFY)


async def _nothing() -> None: ...


class Stage:
    """`during` is what its body does; each run reports one model call."""

    version = 1

    def __init__(self, name: str, *deps: str) -> None:
        self.name, self.deps = name, deps
        self.calls = 0
        self.during: Callable[[], Awaitable[None]] = _nothing
        self.asks: Callable[[], Awaitable[None]] = _nothing  # before the model answers

    async def run(self, ctx: StageContext) -> object:
        self.calls += 1
        await self.asks()
        ctx.services["usage"].record_llm(  # type: ignore[attr-defined]
            "semantic_classify",
            LlmCallUsage(model="m", input_tokens=1, output_tokens=1, duration_ms=1),
            meta=META)
        built_from = {d: await ctx.read(d) for d in self.deps}
        await self.during()
        return {"made": self.name, "from": built_from}

    def key_material(self, services: Mapping[str, object]) -> str:
        return ""


class Report:
    """One Report whose steps are a -> b, c -> d(b, c)."""

    def __init__(self, session_factory, store, database_url: str) -> None:
        self.sf, self.store, self.database_url = session_factory, store, database_url
        self.id = str(uuid.uuid4())
        self.stages = {s.name: s for s in (
            Stage("a"), Stage("b", "a"), Stage("c", "a"), Stage("d", "b", "c"))}
        self.registry = StageRegistry()
        for stage in self.stages.values():
            self.registry.register(stage)
        self.resolver = DagResolver(self.registry.all())

    async def create(self) -> "Report":
        async with self.sf() as s:
            await RegistryRepository(s).create_document(self.id)
            await s.commit()
        return self

    async def request(self, stage: str) -> None:
        async with self.sf() as s:
            await request_processing(s, self.resolver, doc_id=self.id, from_stage=stage)
            await s.commit()

    async def steps(self, stage: str | None = None) -> list[StageRun]:
        query = select(StageRun).where(StageRun.doc_id == self.id).order_by(StageRun.created_at)
        if stage is not None:
            query = query.where(StageRun.stage_name == stage)
        async with self.sf() as s:
            return list(await s.scalars(query))

    async def statuses(self) -> list[tuple[str, str]]:
        return [(s.stage_name, s.status) for s in await self.steps()]

    async def deliver(self, stage: str, *, lease_seconds: int = 120, session_factory=None,
                      database_url: str | None = None, running_limit: int | None = None,
                      lanes: Lanes | None = None) -> tuple[str, ...]:
        step = (await self.steps(stage))[-1]
        return await asyncio.wait_for(run_step(
            step.id, session_factory=session_factory or self.sf, store=self.store,
            registry=self.registry, resolver=self.resolver, services={},
            database_url=database_url or self.database_url, lease_seconds=lease_seconds,
            lanes=lanes or (Lanes(running_limit) if running_limit else None),
        ), timeout=90)

    async def drain(self) -> None:
        """Deliver every queued step until none is left. One may have to wait for
        another, but not all of them."""
        while queued := [name for name, status in await self.statuses() if status == "queued"]:
            before = await self.statuses()
            for name in queued:
                await self.deliver(name)
            assert await self.statuses() != before, f"no queued step could run: {queued}"

    async def outcome(self) -> str | None:
        async with self.sf() as s:
            return await s.scalar(
                select(ProcessingRun.outcome).where(ProcessingRun.doc_id == self.id)
                .order_by(ProcessingRun.requested_at.desc()).limit(1))

    async def run(self) -> ProcessingRun:
        """The latest Processing run."""
        async with self.sf() as s:
            run = await s.scalar(
                select(ProcessingRun).where(ProcessingRun.doc_id == self.id)
                .order_by(ProcessingRun.requested_at.desc()).limit(1))
        assert run is not None
        return run

    async def retry_now(self, stage: str) -> None:
        """The wait before the step's next attempt is over."""
        await self.set_step(stage, available_at=func.clock_timestamp())

    async def charges(self) -> int:
        async with self.sf() as s:
            return await s.scalar(select(func.count()).select_from(LlmUsageEvent)
                                  .where(LlmUsageEvent.doc_id == self.id)) or 0

    async def set_step(self, stage: str, **values: object) -> None:
        step = (await self.steps(stage))[-1]
        async with self.sf() as s:
            await s.execute(sqlalchemy.update(StageRun).where(StageRun.id == step.id)
                            .values(**values))
            await s.commit()

    async def database_time(self) -> datetime:
        async with self.sf() as s:
            return (await s.execute(select(func.clock_timestamp()))).scalar_one()

    async def stored(self) -> list[str]:
        def names() -> list[str]:
            return [o.object_name for o in self.store._client.list_objects(
                self.store._bucket, prefix=f"artifacts/{self.id}/", recursive=True)]
        return await asyncio.to_thread(names)


@pytest.fixture
async def report(session_factory, store, postgres_url) -> Report:
    return await Report(session_factory, store, postgres_url).create()


@pytest.fixture(autouse=True)
def _no_lease_thread_left_behind() -> Iterator[None]:
    yield
    assert [t for t in threading.enumerate() if t.name == "lease"] == []


async def test_a_run_goes_from_its_first_step_to_its_last(report: Report) -> None:
    await report.request("a")
    await report.drain()
    assert await report.outcome() == "complete"
    assert [s.calls for s in report.stages.values()] == [1, 1, 1, 1]
    for step in await report.steps():
        assert step.status == "done" and step.lease_token and step.heartbeat_at
        assert (step.stage_version, step.error, step.error_kind) == (1, None, None)
        assert step.input_hash and step.input_hash in (step.artifact_key or "")
        assert await report.store.exists(step.artifact_key)
    assert await report.charges() == 4


async def test_five_deliveries_run_the_body_once(report: Report) -> None:
    async def work() -> None:
        await asyncio.sleep(1)

    report.stages["a"].during = work
    await report.request("a")
    results = await asyncio.gather(*(report.deliver("a") for _ in range(5)))
    assert report.stages["a"].calls == 1
    assert sorted(map(len, results)) == [0, 0, 0, 0, 2]
    assert await report.statuses() == [("a", "done"), ("b", "queued"), ("c", "queued")]


async def test_two_inputs_that_finish_together_queue_their_step_once(report: Report) -> None:
    """Each finish waits for the Report's lock in its own thread, not on this loop."""
    await report.request("a")
    await report.deliver("a")
    results = await asyncio.gather(report.deliver("b"), report.deliver("c"))
    assert sorted(map(len, results)) == [0, 1]
    assert (await report.statuses())[-1] == ("d", "queued")


async def test_finishing_queues_the_next_steps_in_the_same_transaction(
    report: Report, monkeypatch: pytest.MonkeyPatch
) -> None:
    settle = step_module.settle_run

    async def settle_then_fail(*args: object) -> tuple[str, ...]:
        assert len(await settle(*args)) == 2  # type: ignore[arg-type]
        raise RuntimeError("before the commit")

    monkeypatch.setattr(step_module, "settle_run", settle_then_fail)
    await report.request("a")
    with pytest.raises(RuntimeError, match="before the commit"):
        await report.deliver("a")
    assert await report.statuses() == [("a", "running")]
    assert await report.charges() == 0


async def test_a_blocking_body_keeps_its_lease(report: Report) -> None:
    lease_seconds, ages = 4, []

    async def block() -> None:
        time.sleep(3 * lease_seconds)  # noqa: ASYNC251 -- what `semantic` does
        [step] = await report.steps("a")
        assert step.heartbeat_at is not None
        ages.append(await report.database_time() - step.heartbeat_at)

    report.stages["a"].during = block
    await report.request("a")
    assert len(await report.deliver("a", lease_seconds=lease_seconds)) == 2
    assert ages[0] < timedelta(seconds=lease_seconds / 2)


async def test_a_worker_that_lost_its_lease_writes_nothing(report: Report) -> None:
    async def lose_it() -> None:
        await report.set_step("a", lease_token="another worker")
        await asyncio.sleep(2)  # a renewal notices

    report.stages["a"].during = lose_it
    await report.request("a")
    assert await report.deliver("a", lease_seconds=4) == ()
    [step] = await report.steps()
    assert (step.status, step.lease_token) == ("running", "another worker")
    assert step.output_hash is None and step.artifact_key is None
    assert await report.stored() == [] and await report.charges() == 0


@pytest.mark.parametrize("taken", [False, True])
async def test_a_result_made_during_an_outage_is_kept_if_the_step_is_still_ours(
    report: Report, postgres_url: str, taken: bool
) -> None:
    """The body ends while the lease is no longer safe, before the database is back."""
    with proxied(postgres_url) as (proxy, url, proxy_loop):
        async def up_again() -> None:
            await asyncio.sleep(14.5)  # of a lease of 20 s, safe for 13.3 s
            await proxy.up()

        async def outlast_the_lease() -> None:
            await asyncio.to_thread(proxy.down_from_thread)
            asyncio.run_coroutine_threadsafe(up_again(), proxy_loop)
            if taken:  # by a direct connection: only this worker is cut off
                await report.set_step("a", lease_token="another worker")
            await asyncio.sleep(13.6)
            assert await report.stored() == []

        report.stages["a"].during = outlast_the_lease
        await report.request("a")
        due = await report.deliver("a", lease_seconds=20, database_url=url)
    assert report.stages["a"].calls == 1
    if taken:
        assert due == () and await report.stored() == []
        assert await report.statuses() == [("a", "running")]
    else:
        assert len(due) == 2 and len(await report.stored()) == 1
        assert await report.charges() == 1


@pytest.mark.parametrize("fails", [False, True])
async def test_the_row_refuses_a_worker_whose_lease_was_just_taken(
    report: Report, fails: bool
) -> None:
    """Before any renewal could notice: the lease still looks safe to the worker."""
    async def lose_it() -> None:
        await report.set_step("a", lease_token="another worker")
        if fails:
            raise KeyError("boom")

    report.stages["a"].during = lose_it
    await report.request("a")
    assert await report.deliver("a") == ()
    assert await report.statuses() == [("a", "running")]
    assert await report.charges() == 0


async def test_a_report_deleted_during_a_step_ends_it_quietly(report: Report) -> None:
    async def delete() -> None:
        async with report.sf() as s:
            await DocumentRepository(s).delete(report.id)
            await s.commit()

    report.stages["a"].during = delete
    await report.request("a")
    assert await report.deliver("a") == ()
    assert await report.steps() == []


async def test_a_rerun_request_during_the_run_queues_it_again(report: Report) -> None:
    async def ask_again() -> None:
        await report.request("a")

    report.stages["a"].during = ask_again
    await report.request("a")
    assert len(await report.deliver("a")) == 1
    assert await report.statuses() == [("a", "done"), ("a", "queued")]
    await report.drain()
    assert await report.outcome() == "complete"


async def test_a_result_already_stored_is_reused(report: Report) -> None:
    await report.request("a")
    await report.drain()
    [done] = await report.steps("a")
    await report.request("a")
    await report.drain()
    assert report.stages["a"].calls == 1
    assert [(s.status, s.output_hash) for s in await report.steps("a")] == [
        ("done", done.output_hash)] * 2
    assert await report.outcome() == "complete"


async def test_a_step_waits_for_one_requested_after_it_was_queued(report: Report) -> None:
    await report.request("a")
    for stage in "abc":
        await report.deliver(stage)
    await report.request("c")
    assert await report.deliver("d") == ()
    assert (await report.statuses())[-2:] == [("d", "queued"), ("c", "queued")]
    await report.deliver("c")
    await report.deliver("d")
    assert report.stages["d"].calls == 1
    assert await report.outcome() == "complete"


async def test_a_step_starts_when_it_holds_the_lock(report: Report) -> None:
    """Not when its transaction began: it would look older than what it has read."""
    await report.request("a")
    async with report.sf() as s:
        await RegistryRepository(s).lock_document(report.id)
        delivery = asyncio.create_task(report.deliver("a"))
        await asyncio.sleep(1)
        released = await report.database_time()
        await s.commit()
    await delivery
    [step] = await report.steps("a")
    assert step.started_at is not None and step.started_at >= released


@pytest.mark.parametrize("take", ["lock_document", "try_lock_document"])
async def test_a_worker_frozen_with_the_reports_lock_does_not_keep_it(
    report: Report, monkeypatch: pytest.MonkeyPatch, take: str
) -> None:
    monkeypatch.setattr(registry_module, "IDLE_LIMIT", "1s")
    async with report.sf() as frozen:
        await getattr(RegistryRepository(frozen), take)(report.id)
        async with report.sf() as s:
            await asyncio.wait_for(RegistryRepository(s).lock_document(report.id), timeout=20)
        with pytest.raises(DBAPIError) as ended:
            await frozen.execute(select(1))
        assert connection_failed(ended.value)
        await frozen.invalidate()


async def test_a_renewal_may_not_stand_idle_either(report: Report) -> None:
    """Frozen between its write and its commit, it would keep the sweep from the step."""
    transactions = BoundedTransactions(report.database_url)
    try:
        limit = await transactions.run(
            lambda s: s.scalar(sqlalchemy.text("SHOW idle_in_transaction_session_timeout")),
            seconds=10)
    finally:
        await transactions.close()
    assert limit == "1min"


async def test_a_step_that_is_not_due_is_not_claimed(report: Report) -> None:
    await report.request("a")
    await report.set_step(
        "a", available_at=func.clock_timestamp() + sqlalchemy.text("interval '1 hour'"))
    assert await report.deliver("a") == ()
    assert await report.statuses() == [("a", "queued")]


async def test_a_step_without_its_input_fails_with_the_reason(report: Report) -> None:
    await report.request("b")
    assert await report.deliver("b") == ()
    [step] = await report.steps()
    assert (step.status, step.error_kind) == ("failed", "missing_input")
    assert step.error == "b needs a, which has no completed run"
    assert report.stages["b"].calls == 0 and await report.outcome() == "stopped"


async def test_a_body_that_fails_is_recorded_with_its_charges(report: Report) -> None:
    class Odd(Exception):
        def __repr__(self) -> str:
            return "Odd('bad \x00 text')"

    async def boom() -> None:
        raise Odd

    await report.request("a")
    report.stages["a"].during = boom
    assert await report.deliver("a") == ()
    step, retry = await report.steps()
    assert (step.status, step.error_kind, step.error) == (
        "failed", "code_error", "Odd('bad  text')")
    assert (retry.status, retry.attempt) == ("queued", 2)
    assert await report.charges() == 1 and await report.stored() == []
    await report.retry_now("a")
    assert await report.deliver("a") == ()
    assert await report.charges() == 2
    assert await report.outcome() == "stopped"


async def test_ending_a_lost_step_takes_the_lease_from_its_worker(report: Report) -> None:
    await report.request("a")
    [step] = await report.steps()
    async with report.sf() as s:
        steps = StepRepository(s)
        assert await steps.claim(step.id, "token") is not None
        await steps.fail(step.id, None, kind="worker_lost", error="no heartbeat")
        await s.commit()
    async with report.sf() as s:
        steps = StepRepository(s)
        for write in (steps.renew(step.id, "token"),
                      steps.finish(step.id, "token", output_hash="h", artifact_key="k"),
                      steps.fail(step.id, "token", kind="code_error", error="late")):
            with pytest.raises(LeaseLost):
                await write
    assert [s.error_kind for s in await report.steps()] == ["worker_lost"]


async def test_a_finish_whose_reply_was_lost_is_recognised(
    report: Report, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A renewal then finds the step no longer running, and calls the lease lost."""
    commit, lost = LeaseThread.run, []

    def commit_and_lose_the_reply(self: LeaseThread, fn: Callable) -> object:
        result = commit(self, fn)
        if not lost:
            deadline = time.monotonic() + 10
            while not self.lost and time.monotonic() < deadline:
                time.sleep(0.05)
            lost.append(self.lost)
            raise ConnectionResetError("reply lost")
        return result

    monkeypatch.setattr(LeaseThread, "run", commit_and_lose_the_reply)
    await report.request("a")
    assert len(await report.deliver("a", lease_seconds=4)) == 2
    assert lost == [True]
    assert await report.statuses() == [("a", "done"), ("b", "queued"), ("c", "queued")]
    assert await report.charges() == 1


@contextmanager
def proxied(database_url: str) -> Iterator[tuple[TcpProxy, str, asyncio.AbstractEventLoop]]:
    """Postgres behind a proxy on a loop of its own: the work blocks the test's."""
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    url = urlsplit(database_url)
    proxy = asyncio.run_coroutine_threadsafe(
        TcpProxy(url.hostname or "localhost", url.port or 5432).start(), loop).result(10)
    try:
        yield proxy, urlunsplit(url._replace(
            netloc=f"{url.username}:{url.password}@127.0.0.1:{proxy.port}")), loop
    finally:
        asyncio.run_coroutine_threadsafe(proxy.close(), loop).result(10)
        loop.call_soon_threadsafe(loop.stop)
        thread.join()
        loop.close()


async def test_finishing_waits_out_a_short_database_outage(
    report: Report, postgres_url: str
) -> None:
    with proxied(postgres_url) as (proxy, url, proxy_loop):
        engine = make_engine(url)
        back: list[float] = []

        async def up_again() -> None:
            await asyncio.sleep(5)
            await proxy.up()
            back.append(time.monotonic())

        async def cut() -> None:
            await asyncio.to_thread(proxy.down_from_thread)
            asyncio.run_coroutine_threadsafe(up_again(), proxy_loop)

        report.stages["a"].during = cut
        await report.request("a")
        try:
            due = await report.deliver("a", lease_seconds=30, database_url=url,
                                       session_factory=make_session_factory(engine))
            assert back, "it finished only once the database was back"
        finally:
            await engine.dispose()
    assert len(due) == 2
    assert await report.statuses() == [("a", "done"), ("b", "queued"), ("c", "queued")]
    assert report.stages["a"].calls == 1 and await report.charges() == 1


async def test_a_lease_renews_again_after_the_database_was_away(
    report: Report, postgres_url: str
) -> None:
    async def renew(s: AsyncSession) -> None:
        await s.execute(select(1))

    with proxied(postgres_url) as (proxy, url, proxy_loop), \
            LeaseThread(renew, database_url=url, lease_seconds=4) as lease:
        await asyncio.to_thread(proxy.down_from_thread)
        await asyncio.sleep(3.5)
        assert not lease.safe() and not lease.lost
        asyncio.run_coroutine_threadsafe(proxy.up(), proxy_loop).result(10)
        await asyncio.sleep(2)
        assert lease.safe()
