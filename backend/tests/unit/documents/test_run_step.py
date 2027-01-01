"""`run_step` over repositories and a lease held in memory: what it runs, writes and
queues, and what it does when a commit or the lease fails. The same on a real Postgres,
with real leases and threads, is in tests/integration/documents/test_leased_steps.py."""

import asyncio
import copy
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest

from fdi.modules.documents import StageContext
from fdi.modules.documents.domain.run_facts import CompletedRun
from fdi.modules.documents.pipeline import run as run_module
from fdi.modules.documents.pipeline import step as step_module
from fdi.modules.documents.pipeline.registry import StageRegistry
from fdi.modules.documents.pipeline.resolver import DagResolver
from fdi.modules.documents.pipeline.step import run_step
from fdi.modules.documents.repositories.paid import SavedAnswer
from fdi.modules.documents.repositories.steps import ClaimedStep
from fdi.modules.documents.services import lost_results, paid_calls, processing, retries
from fdi.modules.jobs import LeaseLost
from fdi.shared.llm.call import Operation, Prompt
from fdi.shared.llm.pricing import LlmCallUsage
from tests.unit.documents.test_processing_service import Report

META = Prompt("test", 1, "a test prompt").meta(Operation.SEMANTIC_CLASSIFY)


class Stage:
    version = 1

    def __init__(self, name: str, *deps: str) -> None:
        self.name, self.deps = name, deps
        self.calls = 0
        self.output: object = {"made": name}
        self.during: Callable[[], object] = lambda: None

    async def run(self, ctx: StageContext) -> object:
        self.calls += 1
        for dep in self.deps:
            await ctx.read(dep)
        ctx.services["usage"].record_llm(  # type: ignore[attr-defined]
            "semantic_classify",
            LlmCallUsage(model="m", input_tokens=1, output_tokens=1, duration_ms=1),
            meta=META)
        waited = self.during()
        if asyncio.iscoroutine(waited):
            await waited
        return self.output

    def key_material(self, services: Mapping[str, object]) -> str:
        return ""


class Store:
    def __init__(self) -> None:
        self.objects: dict[str, object] = {}

    async def exists(self, key: str) -> bool:
        return key in self.objects

    async def get_json(self, key: str) -> object:
        return self.objects[key]

    async def put_json(self, key: str, body: object) -> None:
        self.objects[key] = body


class Worker(Report):
    """One Report, its steps a -> b, c -> d(b, c), and a worker that runs them."""

    def __init__(self) -> None:
        super().__init__()
        self.stages = {s.name: s for s in (
            Stage("a"), Stage("b", "a"), Stage("c", "a"), Stage("d", "b", "c"))}
        self.registry = StageRegistry()
        for stage in self.stages.values():
            self.registry.register(stage)
        self.resolver = DagResolver(self.registry.all())
        self.store = Store()
        self.usage: list[str] = []
        self.answers: dict[str, SavedAnswer] = {}  # of `semantic`, by request hash
        self.cost = Decimal(0)
        self.charges: list[str] = []  # the ids of the usage records
        self.services: dict[str, object] = {}
        self.pages: list[int] = []
        self.failed_runs: list[str] = []
        self.running_elsewhere = 0
        self.lease = Lease(self)

    # -- the session and the repositories ----------------------------------------

    async def __aenter__(self) -> "Worker":
        return self

    async def __aexit__(self, *exc: object) -> None: ...

    async def commit(self) -> None: ...

    async def get(self, model: type, id: str) -> object:
        return SimpleNamespace(checksum="abc")

    async def completed_history(self, doc_id: str) -> dict[str, list[CompletedRun]]:
        history: dict[str, list[CompletedRun]] = {}
        for s in self.steps:
            if s.status == "done" and s.artifact_key:
                history.setdefault(s.stage_name, []).append(CompletedRun(
                    s.output_hash or "", s.artifact_key, s.started_at, s.updated_at, s.gaps,
                    s.input_hash or "", s.stage_version or 0, s.processing_run_id))
        return history

    async def record_ocr_usage(self, id: str, *, page_count: int, **_: object) -> None:
        self.pages.append(page_count)

    async def record_llm_call(self, id: str, *, stage_run_id: str, **_: object) -> None:
        assert id not in self.charges, "the primary key"
        self.charges.append(id)
        self.usage.append(stage_run_id)

    async def has_llm_call(self, id: str) -> bool:
        return id in self.charges

    async def saved(self, doc_id: str, stage: str) -> dict[str, SavedAnswer]:
        return dict(self.answers)

    async def find(self, doc_id: str, stage: str, request_hash: str) -> SavedAnswer | None:
        return self.answers.get(request_hash)

    async def add(self, answer_id: str, *, doc_id: str, stage: str, request_hash: str,
                  answer: object) -> bool:
        if request_hash in self.answers:
            return False
        self.answers[request_hash] = SavedAnswer(answer_id, answer)
        return True

    async def replace(self, old_id: str, *, answer_id: str, answer: object) -> bool:
        for request_hash, saved in self.answers.items():
            if saved.id == old_id:
                self.answers[request_hash] = SavedAnswer(answer_id, answer)
                return True
        return False

    async def count(self, doc_id: str, stage: str) -> int:
        return len(self.answers)

    async def calls_behind_result(self, doc_id: str, stage: str) -> int:
        made = {s.id for s in self.steps if s.stage_name == stage}
        return sum(step in made for step in self.usage)

    async def add_cost(self, run_id: str, inr: Decimal) -> None:
        self.cost += inr

    async def unsend(self, step_id: str) -> None:
        step = await self.get_step(step_id)
        assert step is not None
        step.dispatched_at = None

    async def lock_queued(self, step_id: str) -> bool:
        step = await self.get_step(step_id)
        return step is not None and step.status == "queued"

    async def lock_claims(self, lane: str) -> None: ...

    async def count_running(self) -> int:
        return self.running_elsewhere + sum(s.status == "running" for s in self.steps)

    async def claim(self, step_id: str, token: str) -> ClaimedStep | None:
        step = await self.get_step(step_id)
        if step is None or step.status != "queued":
            return None
        step.status, step.lease_token, step.started_at = "running", token, self.now()
        return ClaimedStep(step.id, step.processing_run_id or "", step.doc_id,
                           step.stage_name, step.attempt, "")

    async def record_input(self, step_id: str, token: str, **values: object) -> None:
        step = await self.get_step(step_id)
        for name, value in values.items():
            setattr(step, name, value)

    async def check_lease(self, step_id: str, token: str) -> None:
        step = await self.get_step(step_id)
        if step is None or (step.status, step.lease_token) != ("running", token):
            raise LeaseLost(step_id)

    async def finish(self, step_id: str, token: str, **values: Any) -> bool:
        return await self._end(step_id, token, "done", values)

    async def fail(self, step_id: str, token: str, *, kind: str, error: str) -> bool:
        return await self._end(step_id, token, "failed", {"error_kind": kind, "error": error})

    async def _end(self, step_id: str, token: str, status: str, values: dict[str, Any]) -> bool:
        step = await self.get_step(step_id)
        if step is None or step.lease_token != token:
            raise LeaseLost(step_id)
        if step.status == status:
            return False
        step.status, step.updated_at = status, self.now()
        for name, value in values.items():
            setattr(step, name, value)
        return True

    # -- what only `run_stage` calls --------------------------------------------------

    async def try_claim_artifact(self, key: str) -> bool:
        return True

    async def start_run(self, *_: object) -> None: ...

    async def fail_run(self, run_id: str, error: str) -> None:
        self.failed_runs.append(run_id)

    # -- what a test does --------------------------------------------------------

    async def request(  # type: ignore[override]
        self, stage: str, *, retry: bool = False
    ) -> processing.RequestedRun:
        return await processing.request_processing(
            self, self.resolver, doc_id="doc", from_stage=stage,  # type: ignore[arg-type]
            retry_of=self.runs[-1].id if retry else None)

    def id_of(self, stage: str) -> str:
        return [s.id for s in self.steps if s.stage_name == stage][-1]

    async def deliver(self, stage: str, *, running_limit: int | None = None
                      ) -> tuple[str, ...]:
        return await run_step(
            self.id_of(stage), session_factory=lambda: self, store=self.store,  # type: ignore
            registry=self.registry, resolver=self.resolver, services=self.services, database_url="",
            lease_seconds=120, running_limit=running_limit)

    async def drain(self) -> None:
        """Deliver every step, one that waits for a retry without its wait."""
        for _ in range(100):
            if not (names := self.queued()):
                return
            for name in dict.fromkeys(names):
                await self.deliver(name)
        raise AssertionError(f"it goes on for ever: {self.queued()}")

    def states(self, stage: str) -> list[str]:
        return [s.status for s in self.steps if s.stage_name == stage]


class Lease:
    """A lease the test controls. Each of `failures` undoes one transaction, in order,
    just before it would commit."""

    def __init__(self, worker: Worker) -> None:
        self.worker = worker
        self.failures: list[Exception] = []
        self.is_safe, self.lost = True, False
        self.regains = False  # whether the next renewal succeeds

    def __call__(self, renew: object, **_: object) -> "Lease":
        return self

    def __enter__(self) -> "Lease":
        return self

    def __exit__(self, *exc: object) -> None: ...

    def safe(self) -> bool:
        return self.is_safe and not self.lost

    def check(self) -> None:
        if not self.safe():
            raise LeaseLost("lost")

    def wait_until_safe(self) -> None:
        self.is_safe = self.is_safe or self.regains
        self.check()

    def run(self, fn: Callable) -> object:
        w = self.worker
        saved = copy.copy(w.steps), [dict(s.__dict__) for s in w.steps], list(w.usage)
        answers, cost, charges = dict(w.answers), w.cost, list(w.charges)
        try:
            # Its own thread and loop, as the real one: `semantic` calls it from a loop.
            with ThreadPoolExecutor(1) as thread:
                result = thread.submit(asyncio.run, fn(w)).result()
            if self.failures:
                raise self.failures.pop(0)
        except Exception:
            w.steps, values, w.usage = saved
            w.answers, w.cost, w.charges = answers, cost, charges
            for step, value in zip(w.steps, values, strict=True):
                for name, old in value.items():
                    if not name.startswith("_") and getattr(step, name) != old:
                        setattr(step, name, old)
            raise
        return result


@pytest.fixture
def worker(monkeypatch: pytest.MonkeyPatch) -> Worker:
    worker = Worker()
    for module in (processing, retries, step_module, run_module, lost_results, paid_calls):
        monkeypatch.setattr(module, "RegistryRepository", lambda s: s)
    for module in (processing, retries, step_module, paid_calls):
        monkeypatch.setattr(module, "StepRepository", lambda s: s)
    for module in (retries, lost_results, paid_calls):
        monkeypatch.setattr(module, "PaidAnswerRepository", lambda s: s)
    monkeypatch.setattr(paid_calls, "SAVE_RETRY_SECONDS", 0)
    monkeypatch.setattr(step_module, "LeaseThread", worker.lease)
    monkeypatch.setattr(step_module, "RECORD_RETRY_SECONDS", 0)
    return worker


async def test_a_run_goes_from_its_first_step_to_its_last(worker: Worker) -> None:
    await worker.request("a")
    due = await worker.deliver("a")
    assert due == (worker.id_of("b"), worker.id_of("c"))
    await worker.drain()
    assert {name: s.calls for name, s in worker.stages.items()} == dict.fromkeys("abcd", 1)
    assert worker.runs[-1].outcome == "complete"
    assert all(s.artifact_key in worker.store.objects for s in worker.steps)
    assert worker.usage == [s.id for s in worker.steps]


async def test_a_step_that_is_not_queued_is_not_run(worker: Worker) -> None:
    await worker.request("a")
    await worker.deliver("a")
    assert await worker.deliver("a") == ()
    assert worker.stages["a"].calls == 1


async def test_a_step_waits_for_one_requested_after_it_was_queued(worker: Worker) -> None:
    """`d` is queued, then `c` is asked for again. Run now, `d` would run twice."""
    await worker.request("a")
    for stage in "abc":
        await worker.deliver(stage)
    await worker.request("c")
    assert worker.queued() == ["d", "c"]

    d = await worker.get_step(worker.id_of("d"))
    assert d is not None
    d.dispatched_at = worker.now()
    assert await worker.deliver("d") == ()
    assert worker.queued() == ["d", "c"], "still owed"
    assert d.dispatched_at is None, "its message is used up: sent again once `c` is done"
    worker.stages["c"].output = {"made": "c again"}
    worker.store.objects.clear()
    worker.store.objects.update({s.artifact_key: {} for s in worker.steps
                                 if s.artifact_key and s.stage_name != "c"})
    await worker.deliver("c")
    await worker.deliver("d")
    assert worker.stages["d"].calls == 1
    assert worker.runs[-1].outcome == "complete"


async def test_a_step_without_its_input_fails_with_the_reason(worker: Worker) -> None:
    await worker.request("d")
    await worker.deliver("d")
    step = worker.steps[-1]
    assert (step.status, step.error_kind) == ("failed", "missing_input")
    assert step.error == "d needs b, c, which has no completed run"
    assert worker.stages["d"].calls == 0
    assert worker.runs[-1].outcome == "stopped"


async def test_a_step_does_not_run_on_an_input_that_could_not_be_rebuilt(
    worker: Worker,
) -> None:
    """`d` was queued before `a` was asked for again, and `b` then failed."""
    await worker.request("a")
    for stage in "abc":
        await worker.deliver(stage)
    await worker.request("a")
    worker.store.objects.clear()
    worker.stages["a"].output = {"made": "a again"}
    await worker.deliver("a")
    worker.stages["b"].output = {"bad": float("nan")}
    await worker.deliver("b")
    await worker.deliver("b")
    await worker.deliver("c")
    assert worker.queued() == ["d"]
    await worker.deliver("d")
    assert worker.stages["d"].calls == 0
    d = await worker.get_step(worker.id_of("d"))
    assert d is not None
    assert (d.status, d.error_kind) == ("failed", "outdated_input")
    assert d.error == "d needs b, whose result is out of date"
    assert worker.runs[-1].outcome == "stopped"


async def test_a_body_that_fails_is_recorded_with_its_charges(
    worker: Worker, monkeypatch: pytest.MonkeyPatch
) -> None:
    to_sentry: list[BaseException] = []
    monkeypatch.setattr(step_module, "capture_failure", to_sentry.append)

    def boom() -> None:
        raise KeyError("boom")

    await worker.request("a")
    worker.stages["a"].during = boom
    assert await worker.deliver("a") == ()
    step, retry = worker.steps
    assert (step.status, step.error_kind) == ("failed", "code_error")
    assert step.error == "KeyError('boom')"
    assert [repr(e) for e in to_sentry] == ["KeyError('boom')"]
    assert worker.usage == [step.id]
    assert (retry.status, retry.attempt) == ("queued", 2)
    assert 15 <= worker.waits[retry.id] <= 30
    assert worker.runs[-1].outcome is None
    await worker.deliver("a")
    assert worker.states("a") == ["failed", "failed"]
    assert worker.runs[-1].outcome == "stopped"


async def test_a_lease_lost_during_the_body_writes_nothing(worker: Worker) -> None:
    await worker.request("a")
    worker.stages["a"].during = lambda: setattr(worker.lease, "lost", True)
    assert await worker.deliver("a") == ()
    assert worker.store.objects == {} and worker.usage == []
    assert worker.states("a") == ["running"], "whoever holds it now ends it"


@pytest.mark.parametrize("regains", [True, False])
async def test_a_result_made_while_the_database_was_away_waits_for_a_renewal(
    worker: Worker, regains: bool
) -> None:
    """It was paid for. It is kept if the step turns out to be still this worker's."""
    def outage() -> None:
        worker.lease.is_safe, worker.lease.regains = False, regains

    await worker.request("a")
    worker.stages["a"].during = outage
    due = await worker.deliver("a")
    if regains:
        assert due == (worker.id_of("b"), worker.id_of("c"))
        assert worker.states("a") == ["done"] and len(worker.store.objects) == 1
    else:
        assert due == () and worker.states("a") == ["running"]
        assert worker.store.objects == {} and worker.usage == []


async def test_no_body_starts_while_the_lease_is_not_safe(worker: Worker) -> None:
    """A renewal would succeed, but paid work is not started in the hope of one."""
    await worker.request("a")
    worker.lease.is_safe, worker.lease.regains = False, True
    assert await worker.deliver("a") == ()
    assert worker.stages["a"].calls == 0


async def test_ocr_that_could_not_be_stored_is_still_charged(worker: Worker) -> None:
    """Both runners. The pages were read and billed before the store failed."""
    async def down(key: str, body: object) -> None:
        raise ConnectionRefusedError("store down")

    ocr = Stage("ocr")
    ocr.output = {"pages": [{}, {}, {}]}
    worker.registry.register(ocr)
    worker.resolver = DagResolver(worker.registry.all())
    worker.store.put_json = down  # type: ignore[method-assign]
    await worker.request("ocr")
    await worker.deliver("ocr")
    assert worker.states("ocr") == ["failed", "queued"] and worker.pages == [3]

    with pytest.raises(ConnectionRefusedError, match="store down"):
        await run_module.run_stage(
            doc_id="doc", stage_name="ocr", run_id="legacy", correlation_id=None,
            session_factory=lambda: worker, store=worker.store,  # type: ignore[arg-type]
            registry=worker.registry, resolver=worker.resolver)
    assert worker.failed_runs == ["legacy"] and worker.pages == [3, 3]


async def test_a_failure_after_the_lease_was_taken_writes_nothing(worker: Worker) -> None:
    def taken() -> None:
        worker.steps[0].lease_token = "another worker"
        raise KeyError("boom")

    await worker.request("a")
    worker.stages["a"].during = taken
    assert await worker.deliver("a") == ()
    assert worker.states("a") == ["running"] and worker.usage == []


async def test_a_stored_result_is_reused(worker: Worker) -> None:
    await worker.request("a")
    await worker.deliver("a")
    await worker.drain()
    await worker.request("a")
    await worker.drain()
    assert worker.states("a") == ["done", "done"]
    assert worker.stages["a"].calls == 1


async def test_a_rerun_request_during_the_run_queues_it_again(worker: Worker) -> None:
    await worker.request("a")
    worker.stages["a"].during = lambda: worker.request("a")
    due = await worker.deliver("a")
    assert worker.states("a") == ["done", "queued"]
    assert due == (worker.id_of("a"),) and worker.queued() == ["a"]


async def test_a_finish_is_tried_again_after_the_connection_failed(worker: Worker) -> None:
    await worker.request("a")
    worker.lease.failures = [ConnectionResetError(), ConnectionRefusedError()]
    due = await worker.deliver("a")
    assert due == (worker.id_of("b"), worker.id_of("c"))
    assert worker.queued() == ["b", "c"] and worker.usage == [worker.id_of("a")]


@pytest.mark.parametrize("renewal_noticed", [False, True])
async def test_a_finish_whose_reply_was_lost_is_recognised(
    worker: Worker, renewal_noticed: bool
) -> None:
    """It was committed. A renewal may meanwhile have found the step no longer running
    and called the lease lost."""
    commit = worker.lease.run

    def commit_and_lose_the_reply(fn: Callable) -> object:
        commit(fn)
        worker.lease.lost = renewal_noticed
        worker.lease.run = commit  # type: ignore[method-assign]
        raise ConnectionResetError

    await worker.request("a")
    worker.lease.run = commit_and_lose_the_reply  # type: ignore[method-assign]
    due = await worker.deliver("a")
    assert due == (worker.id_of("b"), worker.id_of("c"))
    assert worker.states("a") == ["done"]
    assert worker.queued() == ["b", "c"], "queued once"
    assert worker.usage == [worker.id_of("a")], "charged once"


async def test_a_finish_gives_up_once_the_lease_is_not_safe(worker: Worker) -> None:
    await worker.request("a")
    tries: list[int] = []

    def down(fn: Callable) -> object:
        tries.append(1)
        worker.lease.is_safe = len(tries) < 3
        raise ConnectionRefusedError

    worker.lease.run = down  # type: ignore[method-assign]
    with pytest.raises(ConnectionRefusedError):
        await worker.deliver("a")
    assert len(tries) == 4, "once more after it stopped being safe"
    assert worker.states("a") == ["running"] and worker.queued() == []


async def test_an_error_in_the_finish_is_raised_and_leaves_nothing(worker: Worker) -> None:
    await worker.request("a")
    worker.lease.failures = [RuntimeError("a bug")]
    with pytest.raises(RuntimeError, match="a bug"):
        await worker.deliver("a")
    assert worker.states("a") == ["running"] and worker.queued() == [] and worker.usage == []


async def test_a_step_beyond_the_limit_is_given_back(worker: Worker) -> None:
    """After an outage more messages wait than may run. The step is sent again once a
    place is free, so it must not count as sent."""
    await worker.request("a")
    step = worker.steps[-1]
    step.dispatched_at = worker.now()
    worker.running_elsewhere = 2
    assert await worker.deliver("a", running_limit=2) == ()
    assert (step.status, step.dispatched_at) == ("queued", None)
    assert worker.stages["a"].calls == 0
    worker.running_elsewhere = 1
    assert len(await worker.deliver("a", running_limit=2)) == 2
