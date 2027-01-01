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
from fdi.modules.documents.domain.lanes import Lane, Lanes
from fdi.modules.documents.domain.run_facts import CompletedRun
from fdi.modules.documents.models import StageRun
from fdi.modules.documents.pipeline import leavings
from fdi.modules.documents.pipeline import run as run_module
from fdi.modules.documents.pipeline import step as step_module
from fdi.modules.documents.pipeline.failures import (
    DEFAULT_RULES,
    BreakerRules,
    FailureKind,
    RetryRules,
    Service,
    StepFailure,
)
from fdi.modules.documents.pipeline.registry import StageRegistry
from fdi.modules.documents.pipeline.resolver import DagResolver
from fdi.modules.documents.pipeline.step import run_step
from fdi.modules.documents.repositories.paid import SavedAnswer
from fdi.modules.documents.repositories.steps import ClaimedStep
from fdi.modules.documents.services import lost_results, paid_calls, processing, retries
from fdi.modules.jobs import LeaseLost
from fdi.shared.llm.call import Operation, Prompt
from fdi.shared.llm.pricing import LlmCallUsage
from tests.unit.documents.conftest import Health
from tests.unit.documents.test_processing_service import Report

META = Prompt("test", 1, "a test prompt").meta(Operation.SEMANTIC_CLASSIFY)


class Stage:
    version = 1

    def __init__(self, name: str, *deps: str) -> None:
        self.name, self.deps = name, deps
        self.calls = 0
        self.output: object = {"made": name}
        self.asks: Callable[[], object] = lambda: None  # before the model answers
        self.during: Callable[[], object] = lambda: None

    async def run(self, ctx: StageContext) -> object:
        self.calls += 1
        for dep in self.deps:
            await ctx.read(dep)
        self.asks()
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

    async def delete_prefix(self, prefix: str) -> None:
        self.objects = {k: v for k, v in self.objects.items() if not k.startswith(prefix)}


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
        # The stages of other Reports' running steps: of all, and of those in a Batch.
        self.running_elsewhere: list[str] = []
        self.batch_steps_elsewhere: list[str] = []
        self.claim_locks: list[str] = []
        self.deleted = False  # the Report
        self.lease = Lease(self)

    # -- the session and the repositories ----------------------------------------

    async def __aenter__(self) -> "Worker":
        return self

    async def __aexit__(self, *exc: object) -> None: ...

    async def commit(self) -> None: ...

    async def get(self, model: type, id: str) -> object:
        return SimpleNamespace(checksum="abc")

    async def get_document(self, doc_id: str, *, fresh: bool = False) -> object:
        return None if self.deleted else SimpleNamespace(
            filename="report.pdf", link_status="linked")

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

    async def lock_claims(self, name: str) -> None:
        self.claim_locks.append(name)

    async def count_running(self, lane: Lane, *, of_batches: bool = False) -> int:
        elsewhere = self.batch_steps_elsewhere if of_batches else self.running_elsewhere
        own = [s.stage_name for s in self.steps if s.status == "running"]
        return sum(lane.takes(stage) for stage in [*elsewhere, *own])

    async def claim(self, step_id: str, token: str) -> ClaimedStep | None:
        step = await self.get_step(step_id)
        if step is None or step.status != "queued":
            return None
        step.status, step.lease_token, step.started_at = "running", token, self.now()
        step.error_kind = step.gaps = None
        return ClaimedStep(step.id, step.processing_run_id or "", step.doc_id,
                           step.stage_name, step.attempt, "")

    async def record_input(self, step_id: str, token: str, **values: object) -> None:
        step = await self.get_step(step_id)
        for name, value in values.items():
            setattr(step, name, value)

    async def renew(self, step_id: str, token: str) -> None:
        await self.check_lease(step_id, token)

    async def check_lease(self, step_id: str, token: str) -> None:
        step = await self.get_step(step_id)
        if step is None or (step.status, step.lease_token) != ("running", token):
            raise LeaseLost(step_id)

    async def last_attempt_before(self, run_id: str, doc_id: str, stage: str) -> StageRun | None:
        return next((s for s in reversed(self.steps)
                     if s.stage_name == stage and s.processing_run_id != run_id), None)

    async def give_back(
        self, step_id: str, token: str, *, has_to_pay: bool = False,
        needs_inr: Decimal | None = None,
    ) -> None:
        await self.check_lease(step_id, token)
        step = await self.get_step(step_id)
        assert step is not None
        step.status, step.lease_token, step.started_at = "queued", None, None
        step.rerun_requested = False
        step.error_kind = "spending_limit" if has_to_pay else None
        step.gaps = {"needs_inr": str(needs_inr)} if has_to_pay and needs_inr else None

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

    # -- what a test does --------------------------------------------------------

    async def request(  # type: ignore[override]
        self, stage: str, *, retry: bool = False
    ) -> processing.RequestedRun:
        return await processing.request_processing(
            self, self.resolver, doc_id="doc", from_stage=stage,  # type: ignore[arg-type]
            retry_of=self.runs[-1].id if retry else None)

    def delete_report(self) -> None:
        self.deleted = True
        self.steps.clear()
        self.store.objects.clear()

    def id_of(self, stage: str) -> str:
        return [s.id for s in self.steps if s.stage_name == stage][-1]

    async def deliver(
        self, stage: str, *, running_limit: int | None = None,
        rules: RetryRules = DEFAULT_RULES, lanes: Lanes | None = None,
    ) -> tuple[str, ...]:
        return await run_step(
            self.id_of(stage), session_factory=lambda: self, store=self.store,  # type: ignore
            registry=self.registry, resolver=self.resolver, services=self.services, database_url="",
            lease_seconds=120, lanes=lanes or (Lanes(running_limit) if running_limit else None),
            rules=rules)

    async def drain(self, *, rules: RetryRules = DEFAULT_RULES) -> None:
        """Deliver every step, one that waits for a retry without its wait."""
        for _ in range(100):
            if not (names := self.queued()):
                return
            for name in dict.fromkeys(names):
                await self.deliver(name, rules=rules)
        raise AssertionError(f"it goes on for ever: {self.queued()}")

    def states(self, stage: str) -> list[str]:
        return [s.status for s in self.steps if s.stage_name == stage]


class Lease:
    """A lease the test controls. Each of `failures` undoes one transaction, in order,
    just before it would commit."""

    def __init__(self, worker: Worker) -> None:
        self.worker = worker
        self.failures: list[Exception] = []
        self.renew: Callable = lambda s: None
        self.is_safe, self.lost = True, False
        self.regains = False  # whether the next renewal succeeds

    def __call__(self, renew: Callable, **_: object) -> "Lease":
        self.renew = renew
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
    for module in (processing, retries, step_module, run_module, lost_results, paid_calls,
                   leavings):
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
    """The pages were read and billed before the store failed."""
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


async def test_a_result_that_says_nothing_about_the_work_is_made_again(worker: Worker) -> None:
    worker.stages["a"].reuses_result = False  # type: ignore[attr-defined]
    await worker.request("a")
    await worker.drain()
    await worker.request("a")
    await worker.drain()
    assert worker.states("a") == ["done", "done"]
    assert [worker.stages[name].calls for name in "abcd"] == [2, 1, 1, 1]


# --- the Report is deleted while its step runs ------------------------------------------------


async def test_what_is_stored_after_the_deletion_is_removed(
    worker: Worker, monkeypatch: pytest.MonkeyPatch
) -> None:
    forgotten: list[tuple[str, object]] = []

    async def forget(doc_id: str, services: Mapping[str, object]) -> None:
        forgotten.append((doc_id, services["vector_store"]))

    store = worker.services["vector_store"] = object()
    worker.stages["a"].forget = forget  # type: ignore[attr-defined]
    worker.store.objects["artifacts/another/a/v1/x.json"] = {}
    put, written = worker.store.put_json, []

    async def put_late(key: str, body: object) -> None:
        worker.deleted = True
        worker.steps.clear()
        await put(key, body)
        written.append(key)

    monkeypatch.setattr(worker.store, "put_json", put_late)
    await worker.request("a")
    step = worker.id_of("a")
    assert await run_step(
        step, session_factory=lambda: worker, store=worker.store,  # type: ignore
        registry=worker.registry, resolver=worker.resolver, services=worker.services,
        database_url="", lease_seconds=120) == ()
    assert len(written) == 1 and written[0].startswith("artifacts/doc/a/")
    assert list(worker.store.objects) == ["artifacts/another/a/v1/x.json"]
    assert forgotten == [("doc", store)] and worker.usage == []


@pytest.mark.parametrize("fails", [False, True])
async def test_a_step_of_a_deleted_report_ends_without_an_error(
    worker: Worker, fails: bool
) -> None:
    def deleted() -> None:
        worker.delete_report()
        if fails:
            raise KeyError("its input is gone")

    worker.stages["a"].during = deleted
    await worker.request("a")
    assert await worker.deliver("a") == ()
    assert worker.store.objects == {} and worker.usage == [] and worker.steps == []


async def test_a_lost_lease_alone_removes_nothing(worker: Worker) -> None:
    """Another worker has the step, and may be using the same files."""
    async def forget(*_: object) -> None:
        raise AssertionError("the Report is still there")

    worker.stages["a"].forget = forget  # type: ignore[attr-defined]
    worker.store.objects["artifacts/doc/x"] = {}
    worker.stages["a"].during = lambda: setattr(worker.lease, "lost", True)
    await worker.request("a")
    assert await worker.deliver("a") == ()
    assert list(worker.store.objects) == ["artifacts/doc/x"]


async def test_a_clean_up_that_fails_does_not_fail_the_step(
    worker: Worker, monkeypatch: pytest.MonkeyPatch
) -> None:
    """And the search entries are removed although the files could not be."""
    forgotten: list[str] = []

    async def forget(doc_id: str, services: Mapping[str, object]) -> None:
        forgotten.append(doc_id)

    async def down(prefix: str) -> None:
        raise ConnectionRefusedError("no MinIO")

    worker.stages["a"].forget = forget  # type: ignore[attr-defined]
    monkeypatch.setattr(worker.store, "delete_prefix", down)
    worker.stages["a"].during = worker.delete_report
    await worker.request("a")
    assert await worker.deliver("a") == ()
    assert forgotten == ["doc"]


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
    worker.running_elsewhere = ["a", "a"]
    assert await worker.deliver("a", running_limit=2) == ()
    assert (step.status, step.dispatched_at) == ("queued", None)
    assert worker.stages["a"].calls == 0
    worker.running_elsewhere = ["a"]
    assert len(await worker.deliver("a", running_limit=2)) == 2


async def test_only_the_steps_in_its_own_lane_keep_a_step_out(worker: Worker) -> None:
    await worker.request("a")
    worker.running_elsewhere = ["semantic", "semantic"]
    assert await worker.deliver("a", lanes=Lanes()) == ()
    assert len(await worker.deliver("a", lanes=Lanes(split=True))) == 2
    worker.running_elsewhere = ["chunks", "chunks"]
    assert await worker.deliver("b", lanes=Lanes(split=True)) == ()


async def test_claims_with_and_without_lanes_wait_for_each_other(worker: Worker) -> None:
    """While the setting is being changed, workers that count different lanes must still
    count one after another."""
    await worker.request("a")
    worker.running_elsewhere = ["a", "a"]
    for lanes in (Lanes(), Lanes(split=True)):
        assert await worker.deliver("a", lanes=lanes) == ()
    assert len(worker.claim_locks) == 2 and len(set(worker.claim_locks)) == 1


# --- a service that is away ---

LLM, STORE = Service.AZURE_OPENAI, Service.OBJECT_STORE


@pytest.fixture
def semantic(worker: Worker) -> Worker:
    """One step that asks a model, and nothing after it."""
    worker.stages = {"semantic": Stage("semantic")}
    worker.registry = StageRegistry()
    worker.registry.register(worker.stages["semantic"])
    worker.resolver = DagResolver(worker.registry.all())
    return worker


def away(service: Service = LLM, *, retry_after: float | None = None) -> Callable[[], object]:
    def fail() -> None:
        raise StepFailure(FailureKind.UNAVAILABLE, "down", service=service,
                          retry_after=retry_after)
    return fail


def numbers(worker: Worker) -> list[tuple[int, str]]:
    return [(s.attempt, s.status) for s in worker.steps]


async def test_an_outage_uses_three_attempts_at_most_however_long_it_lasts(
    semantic: Worker, health: Health
) -> None:
    await semantic.request("semantic")
    semantic.stages["semantic"].asks = away()
    for _ in range(3):
        assert health.state(LLM) == "closed"
        await semantic.deliver("semantic")
    assert health.state(LLM) == "open"
    assert numbers(semantic) == [(1, "failed"), (2, "failed"), (3, "failed"), (3, "queued")]
    waiting = semantic.steps[-1]
    assert semantic.waits[waiting.id] == 0, "only the breaker holds it back"
    assert waiting.owed_since == semantic.steps[-2].created_at

    assert await semantic.deliver("semantic") == ()
    assert semantic.stages["semantic"].calls == 3, "a message from before the outage"

    for wait in (60, 120, 240, 480, 600, 600):
        health.now = health.rows[LLM].retry_at
        assert await health.take_test(LLM, semantic.id_of("semantic"))
        await semantic.deliver("semantic")
        assert health.rows[LLM].retry_at - health.now == wait
    assert {s.attempt for s in semantic.steps} == {1, 2, 3}
    assert semantic.steps[-1].owed_since == waiting.owed_since

    health.now += 600
    assert await health.take_test(LLM, semantic.id_of("semantic"))
    semantic.stages["semantic"].asks = lambda: None
    await semantic.deliver("semantic")
    assert health.state(LLM) == "closed"
    assert semantic.runs[-1].outcome is not None and numbers(semantic)[-1] == (3, "done")


async def test_attempts_an_outage_ended_are_not_counted_afterwards(
    semantic: Worker, health: Health
) -> None:
    """Ten of them after one real failure: the step has all its other attempts left."""
    await semantic.request("semantic")
    semantic.stages["semantic"].asks = away()
    await semantic.deliver("semantic")
    semantic.stages["semantic"].asks = away(retry_after=61)
    await semantic.deliver("semantic")
    for _ in range(9):
        health.now = health.rows[LLM].retry_at
        await health.take_test(LLM, semantic.id_of("semantic"))
        await semantic.deliver("semantic")
    assert numbers(semantic)[-1] == (2, "queued") and len(semantic.steps) == 12

    health.rows.clear()
    semantic.stages["semantic"].asks = away()
    await semantic.deliver("semantic")
    assert numbers(semantic)[-1] == (3, "queued")
    assert 60 <= semantic.waits[semantic.steps[-1].id] <= 120, "after its second failure"


async def test_a_step_at_work_when_the_breaker_opens_loses_no_attempt(
    semantic: Worker, health: Health
) -> None:
    await semantic.request("semantic")

    def fail_during_an_outage() -> None:
        health.open(LLM)
        away()()

    semantic.stages["semantic"].asks = fail_during_an_outage
    await semantic.deliver("semantic")
    assert numbers(semantic) == [(1, "failed"), (1, "queued")]


async def test_a_success_between_failures_keeps_it_closed(
    semantic: Worker, health: Health
) -> None:
    for asks in (away(), away(), lambda: None, away(), away()):
        if not semantic.queued():
            semantic.store.objects.clear()
            await semantic.request("semantic")
        semantic.stages["semantic"].asks = asks
        await semantic.deliver("semantic")
    assert health.state(LLM) == "closed" and health.rows[LLM].failures == 2


async def test_a_step_that_did_not_ask_the_service_says_nothing_about_it(
    semantic: Worker, health: Health
) -> None:
    """Its result was stored already."""
    await semantic.request("semantic")
    await semantic.deliver("semantic")
    await semantic.request("semantic")
    health.open(LLM, test_in=0)
    await health.take_test(LLM, semantic.id_of("semantic"))
    await semantic.deliver("semantic")
    assert semantic.stages["semantic"].calls == 1
    assert health.state(LLM) == "open", "and another step tries it"
    assert health.rows[LLM].retry_at == health.now + 30, "after the same wait"


async def test_a_test_lets_the_others_go_as_soon_as_the_service_answers(
    semantic: Worker, health: Health
) -> None:
    """`semantic` can take hours."""
    await semantic.request("semantic")
    health.open(LLM, test_in=0)
    await health.take_test(LLM, semantic.id_of("semantic"))
    seen: list[str] = []

    async def at_work() -> None:
        await semantic.lease.renew(semantic)
        seen.append(health.state(LLM))

    semantic.stages["semantic"].during = at_work
    await semantic.deliver("semantic")
    assert seen == ["closed"]


async def test_with_the_breakers_off_every_failure_uses_an_attempt(
    semantic: Worker, health: Health
) -> None:
    off = RetryRules(breakers=BreakerRules(enabled=False))
    await semantic.request("semantic")
    semantic.stages["semantic"].asks = away(retry_after=300)
    health.open(LLM)
    for _ in range(5):
        await semantic.deliver("semantic", rules=off)
    assert numbers(semantic) == [(n, "failed") for n in range(1, 6)]
    assert health.used == 0


async def test_a_step_that_needs_another_service_is_not_held_back(
    worker: Worker, health: Health
) -> None:
    health.open(LLM)
    await worker.request("a")
    assert len(await worker.deliver("a")) == 2
    health.open(STORE)
    assert await worker.deliver("b") == ()
    assert worker.stages["b"].calls == 0 and worker.states("b") == ["queued"]


def answers_then_fails(worker: Worker, *, retry_after: float | None = None
                       ) -> Callable[[], object]:
    """Some sections are labelled, the lease is renewed, and then Azure has enough."""
    async def work() -> None:
        await worker.lease.renew(worker)
        away(retry_after=retry_after)()
    return work


async def test_answers_in_the_middle_of_failing_steps_do_not_keep_it_closed(
    semantic: Worker, health: Health
) -> None:
    await semantic.request("semantic")
    semantic.stages["semantic"].during = answers_then_fails(semantic)
    for failures in (1, 2, 3):
        await semantic.deliver("semantic")
        assert health.rows[LLM].failures == failures
    assert health.state(LLM) == "open"


async def test_a_step_that_was_answered_before_it_failed_uses_an_attempt_each_time(
    semantic: Worker, health: Health
) -> None:
    """Each time it is paid for, so it must come to an end, as the test too."""
    await semantic.request("semantic")
    semantic.stages["semantic"].during = answers_then_fails(semantic, retry_after=90)
    for _ in range(20):
        if not semantic.queued():
            break
        if health.state(LLM) != "closed":
            health.now = health.rows[LLM].retry_at
            assert await health.take_test(LLM, semantic.id_of("semantic"))
        await semantic.deliver("semantic")
    assert numbers(semantic) == [(n, "failed") for n in range(1, 6)]


async def test_an_outage_that_others_end_again_and_again_has_an_end(
    semantic: Worker, health: Health
) -> None:
    """Azure asks this step for a long wait each time, and serves another Report between."""
    await semantic.request("semantic")
    semantic.stages["semantic"].asks = away(retry_after=90)
    for delivery in range(20):
        if not semantic.queued():
            break
        health.rows.clear()  # another Report's step was served
        semantic.a_day_has_passed = delivery >= 10
        await semantic.deliver("semantic")
    assert numbers(semantic) == [(1, "failed")] * 11 + [(n, "failed") for n in range(2, 6)]


async def test_a_store_that_reads_and_does_not_write_uses_attempts(
    worker: Worker, health: Health
) -> None:
    await worker.request("a")
    worker.stages["a"].during = away(STORE, retry_after=90)
    for _ in range(20):
        if not worker.queued():
            break
        if health.state(STORE) != "closed":
            health.now = health.rows[STORE].retry_at
            assert await health.take_test(STORE, worker.id_of("a"))
        await worker.deliver("a")
    assert worker.stages["a"].calls == 5


async def test_a_test_that_fails_for_another_reason_waits_as_long_again(
    semantic: Worker, health: Health
) -> None:
    await semantic.request("semantic")
    health.open(LLM, test_in=0)
    await health.take_test(LLM, semantic.id_of("semantic"))

    def bug() -> None:
        raise KeyError("x")

    semantic.stages["semantic"].asks = bug
    await semantic.deliver("semantic")
    assert health.state(LLM) == "open" and health.rows[LLM].retry_at == 30
    assert health.rows[LLM].cooldown == 30, "not doubled: nobody asked the service"
    assert numbers(semantic) == [(1, "failed"), (2, "queued")]


async def test_a_test_that_was_answered_and_fails_for_another_reason_closes_it(
    semantic: Worker, health: Health
) -> None:
    await semantic.request("semantic")
    health.open(LLM, test_in=0)
    await health.take_test(LLM, semantic.id_of("semantic"))

    def bug() -> None:
        raise KeyError("x")

    semantic.stages["semantic"].during = bug
    await semantic.deliver("semantic")
    assert health.state(LLM) == "closed"
