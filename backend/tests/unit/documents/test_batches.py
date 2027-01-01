"""What a Batch changes about a step and a request, over repositories held in memory, and
what a Report added to one is missing. On Postgres, with its locks and the routes, in
tests/integration/documents/test_batches.py."""

from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta

import pytest

from fdi.modules.documents import StageContext
from fdi.modules.documents.domain.batch import BatchStatus, batch_share
from fdi.modules.documents.domain.health import BreakerState
from fdi.modules.documents.domain.lanes import Lanes
from fdi.modules.documents.domain.run_facts import CompletedRun
from fdi.modules.documents.pipeline import step as step_module
from fdi.modules.documents.pipeline.failures import FailureKind, Service, StepFailure
from fdi.modules.documents.pipeline.registry import StageRegistry
from fdi.modules.documents.pipeline.resolver import DagResolver
from fdi.modules.documents.repositories.batches import BatchRow
from fdi.modules.documents.services import paid_calls, processing
from fdi.modules.documents.services.batches import what_is_missing
from fdi.modules.documents.services.processing import HeldByBatch, ReportBusy
from fdi.shared.llm.call import Operation, Prompt
from fdi.shared.llm.pricing import LlmCallUsage
from tests.unit.documents.conftest import Health
from tests.unit.documents.test_dispatching import _S, _Effect
from tests.unit.documents.test_run_step import Stage, Worker, worker  # noqa: F401

META = Prompt("test", 1, "a test prompt").meta(Operation.SEMANTIC_CLASSIFY)
USAGE = LlmCallUsage(model="m", input_tokens=1, output_tokens=1, duration_ms=1)


class Asking(Stage):
    """Makes five paid calls. `before` runs in each, and may raise."""

    def __init__(self) -> None:
        super().__init__("semantic")
        self.asked: list[int] = []
        self.before: Callable[[int], object] = lambda n: None

    async def run(self, ctx: StageContext) -> object:
        self.calls += 1
        for n in range(5):
            def ask(n: int = n) -> str:
                self.asked.append(n)
                self.before(n)
                return "yes"

            ctx.services["paid_calls"].call(  # type: ignore[attr-defined]
                source="semantic_classify", request={"n": n}, meta=META, fn=ask,
                usage_of=lambda _: USAGE, dump=lambda a: a, load=lambda a: a)
        return {"labels": 5}


class Batch:
    """Stands in for `BatchRepository`: the one Batch, of which the Report is part."""

    def __init__(self) -> None:
        self.status = BatchStatus.RUNNING
        self.room = 1000  # so many more calls

    def __call__(self, session: object) -> "Batch":
        return self

    async def holds(self, step_id: str) -> bool:
        return self.status in (BatchStatus.DRAFT, BatchStatus.PAUSED)

    async def holding(self, batch_id: str) -> BatchRow | None:
        return await self.get(batch_id) if await self.holds("") else None

    async def get(self, batch_id: str) -> BatchRow:
        return BatchRow(batch_id, "Ten banks", "admin", self.status, None, None,  # type: ignore
                        datetime(2027, 1, 1, tzinfo=UTC), None, None)

    async def why_stop(self, s: object, step_id: str) -> str | None:
        """Stands in for `services/spending.py`."""
        self.room -= 1
        if self.room < 0:
            return "spending_limit"
        return "paused" if self.status == BatchStatus.PAUSED else None


@pytest.fixture
def batch(monkeypatch: pytest.MonkeyPatch) -> Batch:
    batch = Batch()
    for module in (step_module, processing):
        monkeypatch.setattr(module, "BatchRepository", batch)
    monkeypatch.setattr(paid_calls, "why_stop", batch.why_stop)
    return batch


def made_of(worker: Worker, *stages: Stage) -> None:  # noqa: F811
    worker.stages = {stage.name: stage for stage in stages}
    worker.registry = StageRegistry()
    for stage in stages:
        worker.registry.register(stage)
    worker.resolver = DagResolver(worker.registry.all())


@pytest.fixture
async def asking(worker: Worker, batch: Batch) -> Asking:  # noqa: F811
    """`semantic` is queued, in a run of the Batch."""
    stage = Asking()
    made_of(worker, stage)
    await worker.request("semantic")
    worker.runs[-1].batch_id = "batch"
    return stage


def test_one_place_is_not_a_batchs() -> None:
    assert [batch_share(total) for total in (1, 2, 4)] == [1, 1, 3]


async def test_a_pause_stops_a_step_after_the_call_it_is_in(
    worker: Worker, batch: Batch, asking: Asking  # noqa: F811
) -> None:
    """The row waits with the same attempt, and the answers are kept."""
    def pause(n: int) -> None:
        if n == 2:
            batch.status = BatchStatus.PAUSED

    asking.before = pause
    assert await worker.deliver("semantic") == ()
    [step] = worker.steps
    assert (step.status, step.attempt, step.error_kind) == ("queued", 1, None)
    assert step.lease_token is None and step.started_at is None
    assert asking.asked == [0, 1, 2] and len(worker.answers) == len(worker.charges) == 3
    assert worker.runs[-1].finished_at is None

    assert await worker.deliver("semantic") == ()
    assert asking.calls == 1, "a message from before the pause"
    assert step.dispatched_at is None, "it is sent again once the Batch goes on"

    batch.status = BatchStatus.RUNNING
    await worker.deliver("semantic")
    assert asking.asked == [0, 1, 2, 3, 4], "nothing is asked twice"
    assert [(s.status, s.attempt) for s in worker.steps] == [("done", 1)]
    assert worker.runs[-1].outcome == "complete"


async def test_the_limit_stops_a_step_before_the_call_it_has_no_money_for(
    worker: Worker, batch: Batch, asking: Asking  # noqa: F811
) -> None:
    """It is no failure, and the mark says that the step waits for the limit."""
    batch.room = 2
    assert await worker.deliver("semantic") == ()
    [step] = worker.steps
    assert (step.status, step.attempt, step.error_kind) == ("queued", 1, "spending_limit")
    assert asking.asked == [0, 1] and len(worker.charges) == 2
    assert worker.runs[-1].finished_at is None

    batch.room = 1000
    await worker.deliver("semantic")
    assert asking.asked == [0, 1, 2, 3, 4], "nothing is asked twice"
    assert (step.status, step.attempt, step.error_kind) == ("done", 1, None)


async def test_the_short_question_is_not_asked_at_the_limit_either(
    worker: Worker, batch: Batch, asking: Asking  # noqa: F811
) -> None:
    """Asked when calls have failed, only to see whether the service is there. It costs too."""
    checks: list[int] = []

    def check() -> LlmCallUsage:
        checks.append(1)
        return USAGE

    async def run(ctx: StageContext) -> object:
        ctx.services["paid_calls"].sign_of_life(  # type: ignore[attr-defined]
            source="semantic_classify", meta=META, fn=check, usage_of=lambda usage: usage)
        return {"labels": 0}

    asking.run = run  # type: ignore[method-assign]
    batch.room = 0
    await worker.deliver("semantic")
    [step] = worker.steps
    assert (step.status, step.attempt, step.error_kind) == ("queued", 1, "spending_limit")
    assert checks == [] and worker.charges == []
    batch.room = 1
    await worker.deliver("semantic")
    assert step.status == "done" and len(checks) == len(worker.charges) == 1


async def test_a_step_whose_answers_are_all_saved_needs_no_room(
    worker: Worker, batch: Batch, asking: Asking  # noqa: F811
) -> None:
    """Its worker was lost after the last answer, and since then the limit was reached."""
    await worker.deliver("semantic")
    step = worker.steps[-1]
    step.status, step.output_hash, step.artifact_key = "queued", None, None
    worker.store.objects.clear()
    batch.room = 0
    await worker.deliver("semantic")
    assert step.status == "done" and asking.calls == 2
    assert asking.asked == [0, 1, 2, 3, 4]


async def test_a_pause_in_the_last_attempt_does_not_end_the_step(
    worker: Worker, batch: Batch, asking: Asking  # noqa: F811
) -> None:
    """Nor is it asked for twice, when somebody asked again while it ran."""
    worker.steps[-1].attempt = 5

    def pause(n: int) -> None:
        batch.status = BatchStatus.PAUSED
        worker.steps[-1].rerun_requested = True

    asking.before = pause
    await worker.deliver("semantic")
    [step] = worker.steps
    assert (step.status, step.attempt, step.rerun_requested) == ("queued", 5, False)
    batch.status, asking.before = BatchStatus.RUNNING, lambda n: None
    await worker.deliver("semantic")
    assert [(s.status, s.attempt) for s in worker.steps] == [("done", 5)]
    assert asking.asked == [0, 1, 2, 3, 4] and worker.runs[-1].outcome == "complete"


@pytest.mark.parametrize("answered", [False, True])
async def test_a_pause_is_no_failure_of_the_service(
    worker: Worker, batch: Batch, asking: Asking, health: Health, answered: bool  # noqa: F811
) -> None:
    """A test that was answered has shown that the service is there. One that asked nothing
    is over, and another step takes its place (`_test_due`)."""
    health.open(Service.AZURE_OPENAI, test_in=0)
    assert await health.take_test(Service.AZURE_OPENAI, worker.id_of("semantic"))

    def pause() -> None:
        batch.status = BatchStatus.PAUSED

    if answered:
        asking.before = lambda n: pause()
    else:
        begin = asking.run

        async def run(ctx: StageContext) -> object:
            pause()
            return await begin(ctx)

        asking.run = run  # type: ignore[method-assign]
    await worker.deliver("semantic")
    assert worker.states("semantic") == ["queued"]
    row = health.rows[Service.AZURE_OPENAI]
    assert row.state == (BreakerState.CLOSED if answered else BreakerState.TESTING)


async def test_an_everyday_step_does_not_ask_about_batches(
    worker: Worker, batch: Batch, asking: Asking  # noqa: F811
) -> None:
    worker.runs[-1].batch_id = None
    batch.status = BatchStatus.PAUSED
    await worker.deliver("semantic")
    assert worker.states("semantic") == ["done"]


async def test_a_batch_step_beyond_its_share_is_given_back(
    worker: Worker, batch: Batch, asking: Asking  # noqa: F811
) -> None:
    worker.running_elsewhere = worker.batch_steps_elsewhere = ["semantic"]
    await worker.deliver("semantic", running_limit=2)
    assert worker.states("semantic") == ["queued"]
    worker.batch_steps_elsewhere = []
    await worker.deliver("semantic", running_limit=2)
    assert worker.states("semantic") == ["done"]


async def test_batches_have_a_share_in_each_lane(
    worker: Worker, batch: Batch, asking: Asking  # noqa: F811
) -> None:
    lanes = Lanes(split=True)
    worker.running_elsewhere = worker.batch_steps_elsewhere = ["ocr"]
    await worker.deliver("semantic", lanes=lanes)
    assert worker.states("semantic") == ["queued"]
    worker.running_elsewhere = worker.batch_steps_elsewhere = ["chunks"]
    await worker.deliver("semantic", lanes=lanes)
    assert worker.states("semantic") == ["done"]


@pytest.mark.parametrize(("status", "why"), [
    (BatchStatus.DRAFT, "has not started"), (BatchStatus.PAUSED, "is paused")])
async def test_a_request_for_a_report_that_is_held_names_the_batch(
    worker: Worker, batch: Batch, asking: Asking, status: BatchStatus, why: str  # noqa: F811
) -> None:
    batch.status = status
    with pytest.raises(HeldByBatch, match=f'"Ten banks", which {why}'):
        await worker.request("semantic")
    with pytest.raises(HeldByBatch):
        await worker.request("semantic", retry=True)
    batch.status = BatchStatus.RUNNING
    assert not (await worker.request("semantic")).created, "it joins what is under way"


async def test_a_request_may_not_add_what_costs_money_to_a_batch(
    worker: Worker, batch: Batch  # noqa: F811
) -> None:
    """A step that is free joins, and so does one the Batch is to make anyway."""
    made_of(worker, Stage("ast"), Stage("semantic", "ast"), Stage("chunks", "semantic"))
    await worker.request("ast")
    worker.runs[-1].batch_id = "batch"
    assert not (await worker.request("semantic")).created
    worker.runs[-1].requested_steps = []
    await worker.deliver("ast")
    assert not (await worker.request("semantic")).created
    await worker.deliver("semantic")
    assert not (await worker.request("chunks")).created
    before = worker.queued()
    for stage in ("semantic", "ast"):
        with pytest.raises(HeldByBatch, match='"Ten banks", which is running'):
            await worker.request(stage)
    assert worker.queued() == before and worker.runs[-1].requested_steps == []


async def test_nobody_else_s_retry_joins_the_one_of_a_batch(
    worker: Worker, batch: Batch, asking: Asking  # noqa: F811
) -> None:
    worker.runs[-1].retry_of = "earlier"
    with pytest.raises(ReportBusy):
        await worker.request("semantic", retry=True)


# --- a prompt or model that changed since --------------------------------------------------


class Pinned(Stage):
    """Its prompt is `pin`. Its result has `missing`."""

    def __init__(self, name: str, *deps: str) -> None:
        super().__init__(name, *deps)
        self.pin, self.missing = "old", {}  # type: ignore[var-annotated]

    def key_material(self, services: Mapping[str, object]) -> str:
        return self.pin

    def gaps(self, body: object) -> Mapping[str, object] | None:
        return self.missing or None


@pytest.fixture
async def read(worker: Worker, batch: Batch) -> Worker:  # noqa: F811
    """A Report whose `semantic` has a gap. Since then both prompts have changed."""
    stages = Stage("ast"), Pinned("semantic", "ast"), Pinned("fog_mapping", "semantic")
    made_of(worker, *stages)
    stages[1].missing = {"sections": ["S1"]}
    await worker.request("ast")
    await worker.drain()
    assert worker.runs[-1].outcome == "with_gaps"
    stages[1].pin = stages[2].pin = "new"
    return worker


async def in_a_batch(worker: Worker, stage: str) -> None:  # noqa: F811
    await worker.request(stage)
    worker.runs[-1].batch_id = "batch"
    await worker.drain()


def refused() -> None:
    raise StepFailure(FailureKind.REFUSED, "no")


def calls(worker: Worker) -> list[int]:  # noqa: F811
    return [stage.calls for stage in worker.stages.values()]


async def test_a_batch_leaves_a_gap_whose_prompt_has_changed(read: Worker) -> None:
    """To fill it would pay for every section again, and then for every line."""
    await in_a_batch(read, "semantic")
    assert calls(read) == [1, 1, 1]
    first, last = [s for s in read.steps if s.stage_name == "semantic"]
    assert (last.status, last.artifact_key, last.output_hash, last.gaps) == (
        "done", first.artifact_key, first.output_hash, {"sections": ["S1"]})
    assert (last.input_hash, last.stage_version) == (first.input_hash, first.stage_version)
    assert read.runs[-1].outcome == "with_gaps"
    assert read.runs[-1].gaps == {"semantic": {"sections": ["S1"]}}


async def test_everybody_else_gets_the_new_prompt(read: Worker) -> None:
    await read.request("semantic")
    await read.drain()
    assert calls(read) == [1, 2, 2]


async def test_an_old_result_is_not_kept_for_other_sections(read: Worker) -> None:
    """The gap is the same, but the Report was split anew since."""
    read.stages["ast"].output = read.stages["semantic"].output = {"made": "otherwise"}
    read.stages["ast"].version = 2  # type: ignore[misc]
    await in_a_batch(read, "ast")
    assert calls(read) == [2, 2, 2]


async def test_a_step_that_stopped_is_made_with_the_new_prompt(read: Worker) -> None:
    """Somebody had asked for that."""
    semantic = read.stages["semantic"]
    semantic.asks = refused
    await read.request("semantic")
    await read.drain()
    semantic.asks = lambda: None
    tried = semantic.calls
    await in_a_batch(read, "semantic")
    assert semantic.calls == tried + 1


async def test_a_retry_from_the_batch_gets_the_new_prompt(read: Worker) -> None:
    """Its price was shown, and accepted."""
    await read.request("semantic", retry=True)
    read.runs[-1].batch_id = "batch"
    await read.drain()
    assert read.stages["semantic"].calls == 2


async def test_a_gap_that_could_not_be_filled_is_still_only_a_gap(read: Worker) -> None:
    """A Batch tried while the old prompt was current. Nobody asked for the new one."""
    semantic = read.stages["semantic"]
    assert isinstance(semantic, Pinned)
    semantic.pin, semantic.asks = "old", refused
    await in_a_batch(read, "semantic")
    assert read.runs[-1].outcome == "stopped"
    semantic.pin, semantic.asks = "new", lambda: None
    before = calls(read)
    await in_a_batch(read, "semantic")
    assert calls(read) == before and read.runs[-1].outcome == "with_gaps"


@pytest.mark.parametrize(("of_batch", "retry", "asked_for"), [
    (True, False, False), (False, False, True), (True, True, True)])
async def test_a_step_that_never_began_was_asked_for_only_by_a_person(
    read: Worker, of_batch: bool, retry: bool, asked_for: bool
) -> None:
    await read.request("semantic", retry=retry)
    read.runs[-1].batch_id = "batch" if of_batch else None
    read.steps[-1].status, read.steps[-1].error_kind = "failed", "interrupted"
    await read.close_run(read.runs[-1], "stopped")
    await in_a_batch(read, "semantic")
    assert read.stages["semantic"].calls == (2 if asked_for else 1)


async def test_an_earlier_result_of_the_present_prompt_is_used_again(read: Worker) -> None:
    """The prompt went back to the one before, which had left nothing out."""
    semantic = read.stages["semantic"]
    assert isinstance(semantic, Pinned)
    semantic.missing = {}
    await read.request("semantic")
    await read.drain()
    semantic.pin, semantic.missing = "newest", {"sections": ["S1"]}
    await read.request("semantic")
    await read.drain()
    semantic.pin, semantic.missing = "new", {}
    before = calls(read)
    await in_a_batch(read, "semantic")
    assert calls(read) == before and read.runs[-1].outcome == "complete"


@pytest.mark.parametrize("waits_for", ["ast", None])
async def test_a_request_the_batch_would_answer_with_the_old_result_is_refused(
    read: Worker, waits_for: str | None
) -> None:
    """Whether the Batch has queued the step or only noted that it is to come."""
    made_of(read, read.stages["ast"], read.stages["semantic"])
    await read.request(waits_for or "semantic")
    read.runs[-1].batch_id = "batch"
    read.runs[-1].requested_steps = ["semantic"] if waits_for else []
    with pytest.raises(HeldByBatch):
        await read.request("semantic")


# --- what a Report is missing ------------------------------------------------------------


# ocr -> semantic -> fog_mapping; ocr -> link; (fog_mapping, link) -> facts
REPORT = DagResolver({s.name: s for s in (
    _S("ping"), _S("ocr"), _S("semantic", "ocr"), _S("fog_mapping", "semantic"),
    _Effect("link", "ocr"), _Effect("facts", "fog_mapping", "link"))})


def made(*names: str, **gaps: dict[str, object]) -> dict[str, list[CompletedRun]]:
    """Each made once, in this order."""
    start = datetime(2027, 1, 1, tzinfo=UTC)
    return {name: [CompletedRun(name, name, start + timedelta(minutes=2 * i),
                                start + timedelta(minutes=2 * i + 1), gaps.get(name))]
            for i, name in enumerate(names)}


WHOLE = ("ocr", "semantic", "fog_mapping")


def test_a_new_report_is_missing_everything() -> None:
    assert what_is_missing(REPORT, {}, plans=[]) == (
        frozenset({"ocr", "semantic", "fog_mapping", "link", "facts"}), frozenset())


def test_a_finished_report_is_missing_nothing() -> None:
    nothing = (frozenset(), frozenset())
    assert what_is_missing(REPORT, made(*WHOLE, "link", "facts"), plans=[]) == nothing
    assert what_is_missing(REPORT, made(*WHOLE), plans=[]) == nothing, (
        "it is from before filing and facts were steps")
    assert what_is_missing(REPORT, made(*WHOLE), plans=[["ocr", "link", "facts"]]) == (
        frozenset({"link", "facts"}), frozenset())


def test_gaps_that_can_be_filled_are_asked_for_by_name() -> None:
    gaps = made(*WHOLE, semantic={"sections": [1]}, fog_mapping={"unnamed": True})
    assert what_is_missing(REPORT, gaps, plans=[]) == (frozenset(), frozenset({"semantic"}))


def test_a_step_that_stopped_counts_although_it_has_an_older_result() -> None:
    """But not `ocr`: that would be paid for again with a result in hand."""
    assert what_is_missing(REPORT, made(*WHOLE), plans=[], stopped={"ocr", "fog_mapping"}) == (
        frozenset(), frozenset({"fog_mapping"}))
    assert what_is_missing(REPORT, made("ocr"), plans=[], stopped={"semantic"}) == (
        frozenset({"semantic", "fog_mapping"}), frozenset())
