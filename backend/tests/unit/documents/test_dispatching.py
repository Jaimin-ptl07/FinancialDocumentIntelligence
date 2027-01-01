"""Which queued steps are sent, and what a failed publish leaves behind, over a queue
held in memory. The locks, the clock and two dispatchers at once are on a real Postgres,
in tests/integration/documents/test_dispatching.py."""

import asyncio
import threading
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import TracebackType
from typing import Any

import pytest

from fdi.modules.documents import DagResolver, StageContext
from fdi.modules.documents.domain.batch import BatchStatus
from fdi.modules.documents.domain.health import HealthView
from fdi.modules.documents.domain.lanes import Lanes
from fdi.modules.documents.domain.run_facts import CompletedRun
from fdi.modules.documents.pipeline.failures import (
    BreakerRules,
    FailureKind,
    RetryRules,
    Service,
)
from fdi.modules.documents.repositories.dispatch import (
    DispatchRepository,
    LostStep,
    OpenRun,
    OpenStep,
)
from fdi.modules.documents.services import dispatching, processing, retries
from fdi.modules.documents.services.dispatching import (
    DispatchLimits,
    StepDispatcher,
    choose_steps,
    close_open_steps,
    dispatch_due,
    postpone_step,
    repair_runs,
    restart_points,
    steps_alone,
    sweep_lost_steps,
)
from fdi.modules.retrieval.ports.vector import VectorStoreUnreachable
from tests.unit.documents.conftest import Health
from tests.unit.documents.test_failures import REFUSED_CONNECTION, raised_from
from tests.unit.documents.test_processing_service import Report
from tests.unit.jobs.silent_postgres import SilentPostgres


class _S:
    version = 1

    def __init__(self, name: str, *deps: str) -> None:
        self.name, self.deps = name, deps

    async def run(self, ctx: StageContext) -> object:
        return {}


class _Effect(_S):
    effect = True


# a -> b, c -> d(b, c)
RESOLVER = DagResolver({s.name: s for s in (
    _S("a"), _S("b", "a"), _S("c", "a"), _S("d", "b", "c"))})


def step(name: str, *, run: str | None = None, state: str = "due") -> OpenStep:
    """`name` is "a" or "a1": a stage, and what tells two of them apart."""
    return OpenStep(id=name, run_id=run or name, stage=name[0], correlation_id="c",
                    running=state == "running", sent=state == "sent", due=state == "due")


def chosen(*steps: OpenStep, total: int = 2) -> list[str]:
    return [s.id for s in choose_steps(steps, RESOLVER, Lanes(total))]


def test_running_and_sent_steps_use_up_the_limit() -> None:
    due = [step("a1"), step("a2"), step("a3")]
    assert chosen(*due) == ["a1", "a2"]
    assert chosen(step("b", state="running"), *due) == ["a1"]
    assert chosen(step("b", state="sent"), *due) == ["a1"]
    assert chosen(step("b", state="running"), step("c", state="sent"), *due) == []
    assert chosen(*(step(f"b{n}", state="running") for n in range(3)), *due) == []


def test_a_step_that_is_not_due_yet_is_neither_sent_nor_counted() -> None:
    assert chosen(step("b", state="later"), step("a1"), step("a2")) == ["a1", "a2"]


def test_a_step_behind_another_of_its_report_is_neither_sent_nor_counted() -> None:
    """`d` cannot run before `b` has. Counted, it would hold a place for nothing."""
    assert chosen(step("d", run="r"), step("b", run="r")) == ["b"]
    assert chosen(step("d", run="r", state="sent"), step("b", run="r"), step("a1")) == ["b", "a1"]
    assert chosen(step("d", run="r"), step("b", run="other")) == ["d", "b"]


def test_steps_side_by_side_in_one_report_are_both_sent() -> None:
    assert chosen(step("b", run="r"), step("c", run="r")) == ["b", "c"]


def test_a_step_this_release_does_not_have_is_left_alone() -> None:
    assert chosen(step("z"), step("a1"), total=1) == ["a1"]


# --- Batches ---


def batch(name: str, **values: str) -> OpenStep:
    return replace(step(name, **values), in_batch=True)


def test_a_batch_leaves_one_place_free() -> None:
    steps = [batch(f"a{n}") for n in range(3)]
    assert chosen(*steps) == ["a0"]
    assert chosen(*steps, total=4) == ["a0", "a1", "a2"]
    assert chosen(*steps, total=1) == ["a0"], "the only one there is, when nobody else waits"
    assert chosen(step("b"), *steps) == ["b", "a0"]
    for state in ("running", "sent"):
        assert chosen(batch("b", state=state), *steps, total=3) == ["a0"]
        assert chosen(batch("b", state=state), *steps) == []


# --- lanes ---

LANES = DagResolver({s.name: s for s in (_S("ocr"), _S("semantic"), _S("chunks"), _S("facts"))})


def of(stage: str, n: int = 0, *, state: str = "due", in_batch: bool = False) -> OpenStep:
    return replace(step("x", state=state), id=f"{stage}{n}", run_id=f"{stage}{n}", stage=stage,
                   in_batch=in_batch)


def chosen_by_lane(*steps: OpenStep, **limits: int) -> list[str]:
    return [s.id for s in choose_steps(steps, LANES, Lanes(split=True, **limits))]


def test_long_azure_steps_leave_the_places_of_the_others_free() -> None:
    at_work = [of("semantic", n, state="running") for n in range(2)]
    due = [of("ocr"), of("facts"), of("chunks"), of("chunks", 1)]
    assert chosen_by_lane(*at_work, *due) == ["facts0", "chunks0"]
    assert [s.id for s in choose_steps([*at_work, *due], LANES, Lanes(2))] == []
    assert chosen_by_lane(*(of("chunks", n, state="sent") for n in range(2)), *due) == ["ocr0"]


def test_each_lane_has_its_own_limit() -> None:
    due = [of(stage, n) for n in range(4) for stage in ("ocr", "chunks")]
    assert chosen_by_lane(*due, azure=1, steps=3) == ["ocr0", "chunks0", "chunks1", "chunks2"]


def test_batches_leave_a_place_free_in_each_lane() -> None:
    of_batch = [of(stage, n, in_batch=True) for n in range(2) for stage in ("ocr", "chunks")]
    assert chosen_by_lane(*of_batch) == ["ocr0", "chunks0"]
    at_work = of("semantic", state="running", in_batch=True)
    assert chosen_by_lane(at_work, *of_batch) == ["chunks0"]


async def test_each_step_goes_to_the_queue_of_its_lane() -> None:
    broker = Broker()
    await dispatch_due(
        Queue(of("ocr"), of("chunks")), broker,  # type: ignore[arg-type]
        DispatchLimits(lanes=Lanes(split=True)), resolver=LANES)
    assert [options["queue"] for _, _, options in broker.messages] == ["fdi.azure", "fdi.steps"]


async def test_a_change_of_the_setting_sends_nothing_twice() -> None:
    """What was sent to the one queue counts in the lane it belongs to now, and back."""
    queue, broker = Queue(of("ocr"), of("semantic"), of("chunks"), of("facts")), Broker()
    for lanes in (Lanes(), Lanes(split=True), Lanes()):
        await dispatch_due(queue, broker, DispatchLimits(lanes=lanes),  # type: ignore[arg-type]
                           resolver=LANES)
    assert broker.ids == ["ocr0", "semantic0", "chunks0", "facts0"]
    assert len(queue.locks) == 3 and len(set(queue.locks)) == 1, "they wait for each other"


def test_everyday_steps_may_take_every_place() -> None:
    assert chosen(step("a1"), step("a2"), batch("a3")) == ["a1", "a2"]
    assert chosen(batch("b", state="running"), step("a1"), step("a2")) == ["a1"]


# --- a service that is away ---


SERVICES = DagResolver({s.name: s for s in (
    _S("ocr"), _S("chunks"), _S("semantic"), _S("fog_mapping"), _S("index"))})
LLM, STORE = Service.AZURE_OPENAI, Service.OBJECT_STORE


def chosen_while(away: dict[Service, HealthView], *steps: OpenStep, total: int = 2) -> list[str]:
    return [s.id for s in choose_steps(steps, SERVICES, Lanes(total), away)]


def test_steps_that_need_a_service_that_is_away_stay_and_the_others_go() -> None:
    steps = [of("semantic"), of("fog_mapping"), of("chunks"), of("ocr")]
    assert chosen_while({LLM: HealthView()}, *steps) == ["chunks0", "ocr0"]
    assert chosen_while({STORE: HealthView()}, *steps) == [], "every step needs it"


def test_one_step_tries_the_service() -> None:
    due = {LLM: HealthView(test_due=True)}
    steps = [of("semantic"), of("fog_mapping"), of("semantic", 1), of("chunks")]
    assert chosen_while(due, *steps, total=4) == ["semantic0", "chunks0"]
    everything = {LLM: HealthView(test_due=True), STORE: HealthView(test_due=True)}
    assert chosen_while(everything, *steps, total=4) == ["semantic0"]


def test_a_step_that_is_held_back_takes_no_place() -> None:
    """Its message was sent before the outage, and whoever gets it gives it back."""
    sent = [of("semantic", n, state="sent") for n in range(2)]
    assert chosen_while({LLM: HealthView("other")}, *sent, of("chunks")) == ["chunks0"]
    trying = {LLM: HealthView("semantic0")}
    assert chosen_while(trying, *sent, of("chunks"), of("ocr")) == ["chunks0"]


# --- dispatch_due -------------------------------------------------------------


class Queue:
    """The open steps, standing in for the session factory, its session and the
    repository. What is marked as sent is kept only when it is committed."""

    def __init__(self, *steps: OpenStep) -> None:
        self.steps = list(steps)
        self.sent: list[str] = []
        self.taken: set[str] = set()  # claimed since they were read
        self.fail_commit = False
        self.lane_taken = False
        self.locks: list[str] = []
        self._marked: list[str] = []

    def __call__(self) -> "Queue":
        return self

    async def __aenter__(self) -> "Queue":
        self._marked = []
        return self

    async def __aexit__(self, kind: type[BaseException] | None, exc: BaseException | None,
                        tb: TracebackType | None) -> None: ...

    async def commit(self) -> None:
        if self.fail_commit:
            raise ConnectionError("the reply was lost")
        self.sent += self._marked

    async def lock_dispatch(self, name: str) -> None:
        self.locks.append(name)

    async def try_lock_dispatch(self, name: str) -> bool:
        self.locks.append(name)
        return not self.lane_taken

    async def open_steps(self, resend_after_seconds: int) -> Sequence[OpenStep]:
        return [replace(s, sent=True, due=False) if s.id in self.sent else s
                for s in self.steps]

    async def lock_unsent(self, ids: Sequence[str], resend_after_seconds: int) -> set[str]:
        return set(ids) - self.taken

    async def mark_sent(self, ids: Sequence[str]) -> None:
        self._marked = list(ids)


class Broker:
    def __init__(self, *, accepts: int = 1000) -> None:
        self.accepts = accepts
        self.messages: list[tuple[list[object], dict[str, object], dict[str, Any]]] = []
        self.threads: set[int] = set()

    def apply_async(self, args: list[object], kwargs: dict[str, object], *, queue: str,
                    time_limit: int) -> object:
        self.threads.add(threading.get_ident())
        if len(self.messages) >= self.accepts:
            raise ConnectionRefusedError("no broker")
        self.messages.append((args, kwargs, {"queue": queue, "time_limit": time_limit}))
        return object()

    @property
    def ids(self) -> list[object]:
        return [args[0] for args, _, _ in self.messages]


@pytest.fixture(autouse=True)
def _in_memory(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dispatching, "DispatchRepository", lambda s: s)


async def send(queue: Queue, broker: Broker, limits: DispatchLimits | None = None) -> int:
    return await dispatch_due(queue, broker, limits or DispatchLimits(),  # type: ignore[arg-type]
                              resolver=RESOLVER)


async def test_each_message_names_its_step_and_carries_the_steps_time_limit() -> None:
    limits = DispatchLimits(lanes=Lanes(3), time_limits={"b": 7}, default_time_limit=9)
    broker = Broker()
    assert await send(Queue(step("a"), step("b")), broker, limits) == 2
    assert broker.messages == [
        (["a"], {"correlation_id": "c"}, {"queue": "celery", "time_limit": 9}),
        (["b"], {"correlation_id": "c"}, {"queue": "celery", "time_limit": 7}),
    ]


async def test_what_was_sent_is_not_sent_again() -> None:
    queue, broker = Queue(*(step(f"a{n}") for n in range(10))), Broker()
    assert await send(queue, broker) == 2
    assert await send(queue, broker) == 0
    assert broker.ids == queue.sent == ["a0", "a1"]


async def test_a_step_that_was_claimed_meanwhile_is_not_sent() -> None:
    queue, broker = Queue(step("a1"), step("a2")), Broker()
    queue.taken = {"a1"}
    assert await send(queue, broker) == 1
    assert broker.ids == ["a2"]


async def test_a_broker_that_is_down_is_tried_once_and_what_it_took_is_kept() -> None:
    queue, broker = Queue(step("a1"), step("a2"), step("a3")), Broker(accepts=1)
    assert await send(queue, broker, DispatchLimits(lanes=Lanes(3))) == 1
    assert queue.sent == ["a1"]
    broker.accepts = 1000
    assert await send(queue, broker, DispatchLimits(lanes=Lanes(3))) == 2
    assert queue.sent == ["a1", "a2", "a3"]


async def test_a_message_whose_stamp_was_lost_is_sent_again() -> None:
    """The step may then have two messages: the second finds it claimed."""
    queue, broker = Queue(step("a")), Broker()
    queue.fail_commit = True
    with pytest.raises(ConnectionError):
        await send(queue, broker)
    queue.fail_commit = False
    assert await send(queue, broker) == 1
    assert broker.ids == ["a", "a"]


async def test_publishing_does_not_block_the_event_loop() -> None:
    broker = Broker()
    await send(Queue(step("a")), broker)
    assert threading.get_ident() not in broker.threads


class Transactions:
    """`BoundedTransactions` over a `Queue`, without its clock."""

    def __init__(self, queue: Queue) -> None:
        self.queue = queue

    async def run(self, fn: Callable[[Queue], Awaitable[int]], *, seconds: float) -> int:
        async with self.queue as s:
            result = await fn(s)
            await s.commit()
            return result

    async def close(self) -> None: ...


def dispatcher(queue: Queue, broker: Broker, monkeypatch: pytest.MonkeyPatch) -> StepDispatcher:
    monkeypatch.setattr(dispatching, "BoundedTransactions", lambda url: Transactions(queue))
    return StepDispatcher(queue, broker, DispatchLimits(), RESOLVER,  # type: ignore[arg-type]
                          database_url="")


async def test_flush_never_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    queue = Queue(step("a"))
    queue.fail_commit = True
    await dispatcher(queue, Broker(), monkeypatch).flush()
    queue.fail_commit = False
    await dispatcher(queue, Broker(accepts=0), monkeypatch).flush()
    assert queue.sent == []


async def test_an_upload_does_not_queue_for_the_lane_and_a_worker_does(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """While RabbitMQ is unreachable whoever holds the lane holds it for seconds."""
    queue, broker = Queue(step("a")), Broker()
    queue.lane_taken = True
    await dispatcher(queue, broker, monkeypatch).flush()
    assert broker.ids == []
    await dispatcher(queue, broker, monkeypatch).flush(wait=True)
    assert broker.ids == ["a"]


async def test_a_flush_ends_when_postgres_stops_answering(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(dispatching, "DispatchRepository", DispatchRepository)
    monkeypatch.setattr(dispatching, "FLUSH_SECONDS", 1)
    with SilentPostgres() as server:
        server.go_silent_at("BEGIN")
        flush = StepDispatcher(
            None, Broker(), DispatchLimits(), RESOLVER,  # type: ignore[arg-type]
            database_url=server.url).flush(wait=True)
        await asyncio.wait_for(flush, 10)
        assert server.connections[-1].silent


async def test_a_report_deleted_meanwhile_does_not_end_a_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def gone(*_: object, **__: object) -> None:
        raise processing.ReportGone("doc")

    monkeypatch.setattr(dispatching, "request_processing", gone)
    sender = dispatcher(Queue(), Broker(), monkeypatch)
    assert await sender.request(doc_id="doc", from_stage="a") is False


async def test_a_report_a_batch_holds_back_does_not_end_a_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def held(*_: object, **__: object) -> None:
        raise processing.HeldByBatch("Ten banks", BatchStatus.DRAFT)

    monkeypatch.setattr(dispatching, "request_processing", held)
    sender = dispatcher(Queue(), Broker(), monkeypatch)
    assert await sender.request(doc_id="doc", from_stage="a") is False


def test_the_brief_limits_are_the_defaults() -> None:
    limits = DispatchLimits()
    assert (limits.lanes.total, limits.resend_after_seconds) == (2, 300)
    assert [limits.time_limit(s) for s in ("ocr", "semantic", "chunks")] == [1800, 14400, 3600]


def test_cancelling_a_flush_is_not_swallowed(monkeypatch: pytest.MonkeyPatch) -> None:
    class Slow(Queue):
        async def lock_dispatch(self, name: str) -> None:
            await asyncio.sleep(60)

    async def scenario() -> None:
        flush = dispatcher(Slow(), Broker(), monkeypatch).flush(wait=True)
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(flush, 0.05)

    asyncio.run(scenario())


# --- recovery -----------------------------------------------------------------


class Recovery(Report):
    """A Report whose running steps can lose their worker, and the session."""

    def __init__(self) -> None:
        super().__init__()
        self.lost: dict[str, bool] = {}  # the lost steps' ids: whether timed out
        self.busy = False
        self.held: str | None = None  # the last step that waits for a service

    async def lock_queued(self, step_id: str) -> bool:
        return self.steps[int(step_id)].status == "queued"

    async def wait_for_service(self, step_id: str, error: str) -> None:
        self.steps[int(step_id)].error, self.held = error, step_id

    async def postpone(self, step_id: str, error: str) -> bool:
        step_ = self.steps[int(step_id)]
        if step_.status != "queued":
            return False
        step_.error = error
        return True

    @asynccontextmanager
    async def begin_nested(self) -> AsyncIterator[None]:
        yield

    async def __aenter__(self) -> "Recovery":
        return self

    async def __aexit__(self, *exc: object) -> None: ...

    async def commit(self) -> None: ...

    async def try_lock_document(self, doc_id: str) -> bool:
        return not self.busy

    another_sweeps = False

    async def try_lock_sweep(self) -> bool:
        return not self.another_sweeps

    async def lost_steps(self, *, step_id: str | None = None, **_: object) -> list[LostStep]:
        return [LostStep(s.id, s.processing_run_id or "", s.doc_id, s.stage_name, s.attempt,
                         "", self.lost[s.id])
                for s in self.steps if s.id in self.lost and s.status == "running"
                and step_id in (None, s.id)]

    async def fail(self, step_id: str, token: str | None, *, kind: str, error: str) -> bool:
        step_ = self.steps[int(step_id)]
        step_.status, step_.error_kind, step_.updated_at = "failed", kind, self.now()
        return True

    async def idle_runs(self) -> list[str]:
        busy = {s.processing_run_id for s in self.steps if s.status in ("queued", "running")}
        return [r.id for r in self.runs if r.finished_at is None and r.id not in busy]

    def lose(self, stage: str, *, timed_out: bool = False) -> None:
        self.start(stage)
        self.lost[self._latest(stage).id] = timed_out

    async def sweep(self, rules: RetryRules | None = None) -> int:
        return await sweep_lost_steps(
            self, 120, resolver=RESOLVER, rules=rules or RetryRules())  # type: ignore[arg-type]

    def attempts(self, stage: str) -> list[tuple[int, str, str | None]]:
        return [(s.attempt, s.status, s.error_kind) for s in self.steps if s.stage_name == stage]


@pytest.fixture
def report(monkeypatch: pytest.MonkeyPatch) -> Recovery:
    for module in (processing, dispatching, retries):
        monkeypatch.setattr(module, "RegistryRepository", lambda s: s)
        monkeypatch.setattr(module, "StepRepository", lambda s: s)
    return Recovery()


async def test_a_second_sweep_leaves_the_work_to_the_first(report: Recovery) -> None:
    await report.request("a")
    report.lose("a")
    report.another_sweeps = True
    assert await report.sweep() == 0 and report.attempts("a") == [(1, "running", None)]


async def test_a_lost_step_gets_another_attempt_and_its_run_stays_open(report: Recovery) -> None:
    await report.request("a")
    report.lose("a")
    assert await report.sweep() == 1
    assert report.attempts("a") == [(1, "failed", "worker_lost"), (2, "queued", None)]
    assert report.runs[-1].outcome is None
    assert 15 <= report.waits[report._latest("a").id] <= 30
    assert await report.sweep() == 0


@pytest.mark.parametrize(("timed_out", "kind", "attempts"), [
    (False, "worker_lost", 3), (True, "timed_out", 2)])
async def test_a_step_that_keeps_losing_its_worker_stops(
    report: Recovery, timed_out: bool, kind: str, attempts: int
) -> None:
    await report.request("a")
    for _ in range(attempts):
        report.lose("a", timed_out=timed_out)
        assert await report.sweep() == 1
    assert report.attempts("a") == [(n, "failed", kind) for n in range(1, attempts + 1)]
    assert report.runs[-1].outcome == "stopped"


async def test_each_kind_has_attempts_of_its_own_and_all_together_have_a_limit(
    report: Recovery,
) -> None:
    await report.request("a")
    rules = RetryRules(total=4, attempts={FailureKind.WORKER_LOST: 3, FailureKind.TIMED_OUT: 3})
    for timed_out in (True, False, True, False):
        assert report.queued() == ["a"]
        report.lose("a", timed_out=timed_out)
        await report.sweep(rules)
    assert report.queued() == [], "the fourth attempt was the last, of either kind"
    assert [n for n, _, _ in report.attempts("a")] == [1, 2, 3, 4]


async def test_a_lost_step_that_was_asked_for_again_starts_afresh(report: Recovery) -> None:
    await report.request("a")
    report.lose("a")
    await report.request("a")
    await report.sweep()
    assert report.attempts("a") == [(1, "failed", "worker_lost"), (1, "queued", None)]
    assert report.waits[report._latest("a").id] == 0


async def test_a_report_that_is_busy_is_left_for_the_next_sweep(report: Recovery) -> None:
    await report.request("a")
    report.lose("a")
    report.busy = True
    assert await report.sweep() == 0
    report.busy = False
    assert await report.sweep() == 1


async def test_repair_queues_what_a_run_owes_or_closes_it(report: Recovery) -> None:
    await report.request("a")
    assert await repair_runs(lambda: report, RESOLVER) == 0  # type: ignore[arg-type,return-value]
    report.steps.clear()  # the row was lost
    assert await repair_runs(lambda: report, RESOLVER) == 1  # type: ignore[arg-type,return-value]
    assert report.queued() == ["a"]
    report.steps.clear()
    report.runs[-1].doc_id = None  # its Report was deleted
    assert await repair_runs(lambda: report, RESOLVER) == 1  # type: ignore[arg-type,return-value]
    assert report.runs[-1].outcome == "cancelled"


async def test_a_step_that_could_not_start_stays_queued_however_often(
    report: Recovery,
) -> None:
    """MinIO may be away for hours. That is not the step's fault, and ends nothing."""
    await report.request("a")
    for _ in range(20):
        assert await postpone_step(report, report.steps[-1].id, "no MinIO")  # type: ignore[arg-type]
    assert report.attempts("a") == [(1, "queued", None)]
    assert report.steps[-1].error == "no MinIO"
    assert report.runs[-1].outcome is None


async def test_a_step_another_delivery_started_is_left_to_it(report: Recovery) -> None:
    await report.request("a")
    report.start("a")
    assert not await postpone_step(report, report.steps[-1].id, "no MinIO")  # type: ignore[arg-type]
    assert report.steps[-1].error is None


@pytest.mark.parametrize(("plan", "alone"), [
    ("abcd", set()), ("bd", set()), ("d", set()), ("b", {"b"}),
    ("bcd", set()), ("ab", {"a", "b"}),
])
def test_a_step_asked_for_alone_is_told_by_what_is_missing_after_it(
    plan: str, alone: set[str]
) -> None:
    assert steps_alone(RESOLVER, list(plan)) == alone


class Open:
    """What is open at a rollback, standing in for both repositories."""

    def __init__(self, runs: list[OpenRun], stages: dict[str, set[str]],
                 done: dict[str, str] | None = None) -> None:
        """`done`: the finished steps of a Report, in order."""
        self.runs, self.stages, self.closed = runs, stages, False
        self.done = done or {}

    async def open_stages(self) -> dict[str, set[str]]:
        return self.stages

    async def open_runs(self) -> list[OpenRun]:
        return self.runs

    async def completed_history(self, doc_id: str) -> dict[str, list[CompletedRun]]:
        start = datetime(2027, 1, 1, tzinfo=UTC)
        return {name: [CompletedRun(name, name, start + timedelta(minutes=2 * i),
                                    start + timedelta(minutes=2 * i + 1))]
                for i, name in enumerate(self.done.get(doc_id, "").split())}

    async def close_everything(self, error: str) -> None:
        self.closed = True


async def test_a_rollback_sets_a_step_asked_for_alone_apart(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reprocessed from it, the older release would go on to the stages that cost money."""
    found = Open(
        [OpenRun("full", ["b", "d"], []), OpenRun("alone", ["b"], [])],
        {"full": {"b"}, "alone": {"b"}, "older": {"c"}})
    monkeypatch.setattr(dispatching, "DispatchRepository", lambda s: found)
    monkeypatch.setattr(dispatching, "RegistryRepository", lambda s: found)
    closed = await close_open_steps(object(), RESOLVER)  # type: ignore[arg-type]
    assert closed.restart == {"full": ["b"], "older": ["c"]}
    assert closed.backfill == ["alone"]
    assert found.closed


# a -> paid -> reason; a -> link; (reason, link) -> facts
WITH_EFFECTS = DagResolver({s.name: s for s in (
    _S("a"), _S("paid", "a"), _S("reason", "paid"),
    _Effect("link", "a"), _Effect("facts", "reason", "link"))})


@pytest.mark.parametrize(("plan", "alone"), [
    (["a"], {"a"}), (["a", "link"], {"a"}),
    (["a", "paid", "reason"], set()),  # stored by the release before the effects
    (["a", "link", "paid", "reason", "facts"], set()), (["facts"], set()),
])
def test_an_effect_does_not_make_a_step_look_asked_for_alone(
    plan: list[str], alone: set[str]
) -> None:
    assert steps_alone(WITH_EFFECTS, plan) == alone


async def test_a_rollback_leaves_effects_to_the_backfills(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The older release answers 422 for them, and files and projects a Report only
    when it passes the steps before them."""
    plan = ["a", "link", "paid", "reason", "facts"]
    found = Open(
        [OpenRun("early", plan, []), OpenRun("unfiled", plan, []),
         OpenRun("unprojected", plan, []), OpenRun("filed", plan, []),
         OpenRun("backfill", ["a", "link"], []),
         # A backfill, joined by a request for `reason` and what follows: still owed.
         OpenRun("joined", ["a", "link", "reason", "facts"], ["reason"])],
        {"early": {"a"}, "unfiled": {"link", "paid"}, "unprojected": {"facts"},
         "filed": {"facts", "reason"}, "backfill": {"link"}, "joined": {"a"}},
        {"filed": "a link paid"})
    monkeypatch.setattr(dispatching, "DispatchRepository", lambda s: found)
    monkeypatch.setattr(dispatching, "RegistryRepository", lambda s: found)
    closed = await close_open_steps(object(), WITH_EFFECTS)  # type: ignore[arg-type]
    assert closed.restart == {"early": ["a"], "unfiled": ["paid"], "filed": ["reason"],
                              "joined": ["reason"]}
    assert closed.backfill == ["backfill", "joined", "unfiled", "unprojected"]


async def test_a_rollback_does_not_list_what_a_batch_held_back_as_to_be_reprocessed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    found = Open([OpenRun("everyday", ["b", "d"], []),
                  OpenRun("held", ["a", "b", "c", "d"], [], held=True)],
                 {"everyday": {"b"}, "held": {"a"}})
    monkeypatch.setattr(dispatching, "DispatchRepository", lambda s: found)
    monkeypatch.setattr(dispatching, "RegistryRepository", lambda s: found)
    closed = await close_open_steps(object(), RESOLVER)  # type: ignore[arg-type]
    assert closed.restart == {"everyday": ["b"]} and closed.held == {"held": ["a"]}
    assert found.closed


async def test_a_rollback_names_a_report_whose_filing_had_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Nothing of it is open, and reprocessing from `reason` would not file it."""
    found = Open([OpenRun("r", ["a", "link", "paid", "reason", "facts"], [])],
                 {"r": {"reason"}}, {"r": "a paid"})
    monkeypatch.setattr(dispatching, "DispatchRepository", lambda s: found)
    monkeypatch.setattr(dispatching, "RegistryRepository", lambda s: found)
    closed = await close_open_steps(object(), WITH_EFFECTS)  # type: ignore[arg-type]
    assert (closed.restart, closed.backfill) == ({"r": ["reason"]}, ["r"])


def test_an_effect_is_sent_although_what_it_follows_is_running() -> None:
    steps = [replace(step(stage, run="r", state=state), stage=stage)
             for stage, state in (("paid", "running"), ("facts", "due"), ("reason", "due"))]
    assert [s.stage for s in choose_steps(steps, WITH_EFFECTS, Lanes(3))] == ["facts"]


def test_a_rollback_reprocesses_from_the_topmost_open_steps() -> None:
    assert restart_points(RESOLVER, {"d", "b", "c"}) == ["b", "c"]
    assert restart_points(RESOLVER, {"a", "d"}) == ["a"]
    assert restart_points(RESOLVER, {"gone"}) == ["gone"]
    assert restart_points(RESOLVER, set()) == []


# --- an outage ---


async def test_the_step_that_is_sent_to_try_a_service_is_remembered(health: Health) -> None:
    health.open(Service.OBJECT_STORE)
    queue, broker = Queue(step("a1"), step("a2")), Broker()
    assert await send(queue, broker) == 0
    health.now = 30
    assert await send(queue, broker) == 1
    assert health.state(Service.OBJECT_STORE) == "testing"
    assert await health.blocked() == {Service.OBJECT_STORE: HealthView("a1")}
    health.now = 1000
    assert await send(queue, broker) == 0, "one at a time"
    health.lost.add("a1")
    assert await send(queue, broker) == 1
    assert broker.ids == ["a1", "a2"]


async def test_a_step_that_was_not_sent_does_not_become_the_test(health: Health) -> None:
    health.open(Service.OBJECT_STORE, test_in=0)
    queue = Queue(step("a1"))
    assert await send(queue, Broker(accepts=0)) == 0
    assert health.state(Service.OBJECT_STORE) == "open"


async def test_nothing_is_held_back_with_the_breakers_off(health: Health) -> None:
    health.open(Service.OBJECT_STORE)
    limits = DispatchLimits(breakers=BreakerRules(enabled=False))
    assert await send(Queue(step("a1")), Broker(), limits) == 1
    assert health.used == 0


async def test_a_step_that_cannot_start_counts_against_the_service_and_then_waits_for_it(
    report: Recovery, health: Health
) -> None:
    down = raised_from(RuntimeError("no bucket"), REFUSED_CONNECTION)
    await report.request("a")
    [queued] = report.steps
    for _ in range(3):
        assert report.held is None
        assert await postpone_step(
            report, queued.id, "no MinIO", cause=down)  # type: ignore[arg-type]
    assert health.state(Service.OBJECT_STORE) == "open"
    assert report.held == queued.id, "no wait of its own: it goes when MinIO is back"
    assert (queued.status, queued.attempt, queued.error) == ("queued", 1, "no MinIO")


@pytest.mark.parametrize("cause", [
    KeyError("x"), ConnectionRefusedError(), VectorStoreUnreachable("x")])
async def test_another_reason_why_a_step_cannot_start_counts_against_nothing(
    report: Recovery, health: Health, cause: Exception
) -> None:
    await report.request("a")
    for _ in range(4):
        await postpone_step(report, report.steps[0].id, "x", cause=cause)  # type: ignore[arg-type]
    assert health.rows == {} and report.held is None
