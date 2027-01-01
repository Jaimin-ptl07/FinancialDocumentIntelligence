"""What a Batch changes about a step and a request, over repositories held in memory, and
what a Report added to one is missing. On Postgres, with its locks and the routes, in
tests/integration/documents/test_batches.py."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest

from fdi.modules.documents import StageContext
from fdi.modules.documents.domain.batch import BatchStatus, batch_share
from fdi.modules.documents.domain.health import BreakerState
from fdi.modules.documents.domain.run_facts import CompletedRun
from fdi.modules.documents.pipeline import step as step_module
from fdi.modules.documents.pipeline.failures import Service
from fdi.modules.documents.pipeline.registry import StageRegistry
from fdi.modules.documents.pipeline.resolver import DagResolver
from fdi.modules.documents.repositories.batches import BatchRow
from fdi.modules.documents.services import paid_calls, processing
from fdi.modules.documents.services.batches import what_is_missing
from fdi.modules.documents.services.processing import HeldByBatch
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

    def __call__(self, session: object) -> "Batch":
        return self

    async def holds(self, step_id: str) -> bool:
        return self.status in (BatchStatus.DRAFT, BatchStatus.PAUSED)

    async def holding(self, batch_id: str) -> BatchRow | None:
        if not await self.holds(""):
            return None
        return BatchRow(batch_id, "Ten banks", "admin", self.status, None, None,  # type: ignore
                        datetime(2027, 1, 1, tzinfo=UTC), None, None)

    async def why_stop(self, step_id: str) -> str | None:
        return "paused" if self.status == BatchStatus.PAUSED else None


@pytest.fixture
def batch(monkeypatch: pytest.MonkeyPatch) -> Batch:
    batch = Batch()
    for module in (step_module, paid_calls, processing):
        monkeypatch.setattr(module, "BatchRepository", batch)
    return batch


@pytest.fixture
async def asking(worker: Worker, batch: Batch) -> Asking:  # noqa: F811
    """`semantic` is queued, in a run of the Batch."""
    stage = Asking()
    worker.stages = {"semantic": stage}
    worker.registry = StageRegistry()
    worker.registry.register(stage)
    worker.resolver = DagResolver(worker.registry.all())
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
    worker.running_elsewhere = worker.batch_steps_elsewhere = 1
    await worker.deliver("semantic", running_limit=2)
    assert worker.states("semantic") == ["queued"]
    worker.batch_steps_elsewhere = 0
    await worker.deliver("semantic", running_limit=2)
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
