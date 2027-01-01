"""What a run does when a stored result has gone: it makes it again, once and only if that
is free, and starts no paid step that was not due. Over the in-memory worker of
test_run_step.py."""

from collections.abc import Callable
from typing import Any

import minio.error
import pytest

from fdi.modules.documents import DagResolver
from fdi.modules.documents.pipeline.failures import FailureKind, Service, StepFailure
from fdi.modules.documents.pipeline.registry import StageRegistry
from fdi.modules.documents.services import processing
from tests.unit.documents.conftest import Health
from tests.unit.documents.test_run_step import Stage, Store, Worker, worker  # noqa: F401


def no_such_key(key: str) -> minio.error.S3Error:
    response: Any = type("Response", (), {"status": 404, "headers": {}, "data": b""})()
    return minio.error.S3Error(response, "NoSuchKey", "gone", f"/artifacts/{key}", "r", "h",
                               object_name=key)


class Bucket(Store):
    """`drops`: a stage whose result disappears as soon as it is stored."""

    drops = ""
    down = False

    async def exists(self, key: str) -> bool:
        if self.down:
            raise ConnectionRefusedError("store down")
        return await super().exists(key)

    async def get_json(self, key: str) -> object:
        if key not in self.objects:
            raise no_such_key(key)
        return await super().get_json(key)

    async def put_json(self, key: str, body: object) -> None:
        if f"/{self.drops}/" not in key:
            await super().put_json(key, body)


class Processed(Worker):
    """ocr -> ast -> semantic -> chunks(ast, semantic) -> index, and quality(ast)."""

    store: Bucket

    def __init__(self) -> None:
        super().__init__()
        self.stages = {s.name: s for s in (
            Stage("ocr"), Stage("ast", "ocr"), Stage("semantic", "ast"),
            Stage("chunks", "ast", "semantic"), Stage("index", "chunks"),
            Stage("quality", "ast"))}
        self.registry = StageRegistry()
        for stage in self.stages.values():
            self.registry.register(stage)
        self.resolver = DagResolver(self.registry.all())
        self.store = Bucket()

    def lose(self, stage: str) -> None:
        del self.store.objects[self.key_of(stage)]

    def key_of(self, stage: str) -> str:
        return [s.artifact_key or "" for s in self.steps
                if s.stage_name == stage and s.status == "done"][-1]

    def calls(self, *stages: str) -> list[int]:
        return [self.stages[s].calls for s in stages]

    def ended_as(self, stage: str) -> str | None:
        return [s.error_kind for s in self.steps if s.stage_name == stage][-1]


@pytest.fixture
async def report(worker: Worker) -> Processed:  # noqa: F811  -- for its patches
    processed = Processed()
    worker.lease.worker = processed
    processed.lease = worker.lease
    await processed.request("ocr")
    await processed.drain()
    assert processed.runs[-1].outcome == "complete"
    return processed


def raising(exc: BaseException) -> Callable[[], object]:
    def fail() -> None:
        raise exc
    return fail


async def test_a_lost_result_is_made_again_and_the_step_then_runs(report: Processed) -> None:
    report.lose("ast")
    report.lose("chunks")
    await report.request("chunks")
    await report.drain()
    assert report.states("chunks") == ["done", "failed", "done"]
    assert report.ended_as("chunks") is None
    assert report.calls("ocr", "ast", "semantic", "chunks") == [1, 2, 1, 3]
    assert report.runs[-1].outcome == "complete"


async def test_a_result_is_made_again_once_in_a_run(report: Processed) -> None:
    """Its own success does not count as a fresh start."""
    report.lose("ast")
    report.lose("chunks")
    report.store.drops = "ast"
    await report.request("chunks")
    await report.drain()
    assert report.calls("ast") == [2]
    assert report.states("chunks") == ["done", "failed", "failed"]
    assert report.runs[-1].gaps == {"chunks": {"stopped": "missing_input"},
                                    "index": {"not_made": True}}


@pytest.mark.parametrize(("lost", "stage"), [("semantic", "chunks"), ("ocr", "ast")])
async def test_a_result_that_cost_money_is_not_made_again(
    report: Processed, lost: str, stage: str
) -> None:
    report.lose(lost)
    report.lose(stage)
    await report.request(stage)
    await report.drain()
    assert report.calls("ocr", "semantic") == [1, 1]
    assert report.ended_as(stage) == "missing_input"
    assert report.runs[-1].outcome == "with_gaps", "what it has can still be searched"


async def test_a_paid_step_is_not_repeated_because_a_lost_result_came_out_different(
    report: Processed,
) -> None:
    report.lose("ast")
    report.lose("chunks")
    report.stages["ast"].output = {"made": "by a newer release"}
    await report.request("chunks")
    await report.drain()
    assert report.calls("ast", "semantic") == [2, 1]
    assert report.ended_as("semantic") == "missing_input"
    assert report.runs[-1].outcome == "with_gaps"


async def test_a_paid_step_that_somebody_asks_for_meanwhile_is_made(report: Processed) -> None:
    report.lose("ast")
    report.lose("chunks")
    report.stages["ast"].output = {"made": "by a newer release"}
    await report.request("chunks")
    await report.deliver("chunks")
    await report.request("semantic")
    await report.drain()
    assert report.calls("ast", "semantic") == [2, 2]
    assert report.runs[-1].outcome == "complete"


async def test_a_paid_step_that_was_due_anyway_is_made(worker: Worker) -> None:  # noqa: F811
    report = Processed()
    worker.lease.worker = report
    report.lease = worker.lease
    await report.request("ocr")
    await report.deliver("ocr")
    await report.deliver("ast")
    report.lose("ast")
    await report.drain()
    assert report.calls("ocr", "ast", "semantic") == [1, 2, 1]
    assert report.runs[-1].outcome == "complete"


async def test_a_paid_step_that_was_due_is_made_when_it_notices_the_loss_itself(
    worker: Worker,  # noqa: F811
) -> None:
    report = Processed()
    worker.lease.worker = report
    report.lease = worker.lease
    await report.request("ocr")
    await report.deliver("ocr")
    await report.deliver("ast")
    report.lose("ast")
    await report.deliver("semantic")
    assert report.ended_as("semantic") == "missing_input"
    await report.drain()
    assert report.calls("ocr", "ast") == [1, 2]
    assert report.states("semantic") == ["failed", "done"]
    assert report.runs[-1].outcome == "complete"


async def test_a_paid_step_that_was_asked_for_is_made_although_its_input_was_lost(
    report: Processed,
) -> None:
    report.lose("ast")
    report.lose("semantic")
    await report.request("semantic")
    await report.deliver("semantic")
    await report.drain()
    assert report.calls("ocr", "ast") == [1, 2]
    assert report.states("semantic") == ["done", "failed", "done"]
    assert report.runs[-1].outcome == "complete"


async def test_a_paid_step_that_waited_for_a_retry_is_made_although_its_input_was_lost(
    worker: Worker,  # noqa: F811
) -> None:
    report = Processed()
    worker.lease.worker = report
    report.lease = worker.lease
    semantic = report.stages["semantic"]
    semantic.during = raising(StepFailure(FailureKind.UNAVAILABLE, "down"))
    await report.request("ocr")
    for stage in ("ocr", "ast", "semantic"):
        await report.deliver(stage)
    semantic.during = lambda: None
    report.lose("ast")
    await report.deliver("semantic")
    await report.drain()
    assert report.calls("ocr", "ast") == [1, 2]
    assert report.states("semantic") == ["failed", "failed", "done"]
    assert report.runs[-1].outcome == "complete"


async def test_a_paid_step_that_an_outage_held_up_is_made_although_its_input_was_lost(
    worker: Worker, health: Health,  # noqa: F811
) -> None:
    """It was queued again with the same attempt number."""
    report = Processed()
    worker.lease.worker = report
    report.lease = worker.lease
    semantic = report.stages["semantic"]
    semantic.during = raising(StepFailure(
        FailureKind.UNAVAILABLE, "down", service=Service.AZURE_OPENAI, retry_after=61))
    await report.request("ocr")
    for stage in ("ocr", "ast", "semantic"):
        await report.deliver(stage)
    assert [s.attempt for s in report.steps if s.stage_name == "semantic"] == [1, 1]
    semantic.during = lambda: None
    health.rows.clear()
    report.lose("ast")
    await report.deliver("semantic")
    await report.drain()
    assert report.calls("ocr", "ast") == [1, 2]
    assert report.states("semantic") == ["failed", "failed", "done"]
    assert report.runs[-1].outcome == "complete"


async def test_a_paid_step_that_stopped_stays_stopped(worker: Worker) -> None:  # noqa: F811
    report = Processed()
    worker.lease.worker = report
    report.lease = worker.lease
    report.stages["semantic"].during = raising(StepFailure(FailureKind.REFUSED, "no"))
    await report.request("ocr")
    for stage in ("ocr", "ast", "semantic"):
        await report.deliver(stage)
    report.lose("ast")
    await report.drain()
    assert report.calls("ast", "semantic", "quality") == [2, 1, 2]
    assert report.runs[-1].outcome == "stopped"
    assert report.runs[-1].gaps == {
        "semantic": {"stopped": "refused"}, "chunks": {"not_made": True},
        "index": {"not_made": True}}


async def test_a_lost_result_the_step_looked_up_itself_is_made_again(report: Processed) -> None:
    """`facts` reads more than the results it is given."""
    report.lose("index")
    key = report.key_of("ast")
    report.lose("ast")

    def read_ast() -> None:
        if key not in report.store.objects:
            raise RuntimeError("unreadable") from no_such_key(key)

    report.stages["index"].during = read_ast
    await report.request("index")
    await report.deliver("index")
    assert report.queued() == ["ast"]
    await report.drain()
    assert report.calls("ast", "semantic", "chunks", "index") == [2, 1, 1, 3]
    assert report.runs[-1].outcome == "complete"


async def test_nothing_is_started_that_the_report_never_had(report: Processed) -> None:
    report.steps = [s for s in report.steps if s.stage_name not in ("semantic", "chunks", "index")]
    report.lose("ast")
    report.lose("quality")
    await report.request("quality")
    await report.drain()
    assert report.calls("ast", "quality", "semantic") == [2, 3, 1]
    assert report.runs[-1].outcome == "complete"


async def test_a_lost_object_no_step_made_stops_the_step(report: Processed) -> None:
    """The uploaded PDF, say."""
    report.store.objects.clear()
    report.stages["ocr"].during = raising(no_such_key("documents/x.pdf"))
    await report.request("ocr")
    await report.drain()
    assert report.calls("ocr") == [2]
    assert report.ended_as("ocr") == "missing_input"


async def test_a_store_that_goes_away_meanwhile_is_waited_for(report: Processed) -> None:
    report.lose("quality")
    report.lose("ast")

    await report.request("quality")
    exists = report.store.exists
    asked: list[str] = []

    async def then_down(key: str) -> bool:
        asked.append(key)
        report.store.down = len(asked) > 1
        return await exists(key)

    report.store.exists = then_down  # type: ignore[method-assign]
    await report.deliver("quality")
    report.store.exists = exists  # type: ignore[method-assign]
    assert report.ended_as("quality") is None and report.queued() == ["quality"]
    assert report.states("quality") == ["done", "failed", "queued"]
    assert report.steps[-2].error_kind == "unavailable"


async def test_what_is_refused_is_not_tried_again(report: Processed) -> None:
    report.lose("quality")
    report.stages["quality"].during = raising(StepFailure(FailureKind.REFUSED, "no"))
    await report.request("quality")
    await report.drain()
    assert report.calls("quality") == [2]
    assert report.runs[-1].gaps == {"quality": {"stopped": "refused"}}


async def test_a_step_that_stopped_does_not_stop_the_others(
    worker: Worker,  # noqa: F811
) -> None:
    worker.stages["b"].during = raising(KeyError("boom"))
    await worker.request("a")
    await worker.drain()
    assert worker.states("b") == ["failed", "failed"] and worker.states("c") == ["done"]
    assert worker.states("d") == []
    assert worker.runs[-1].gaps == {"b": {"stopped": "code_error"}, "d": {"not_made": True}}


# --- an input that is out of date, of a run that does not cover it ------------------------


async def overtaken(report: Processed, stage: str) -> None:
    """`stage` has finished again, and nothing after it has."""
    await report.request(stage)
    await report.deliver(stage)
    report.steps = [s for s in report.steps if s.status == "done"]
    report.runs[-1].finished_at = report.now()


async def request_alone(report: Processed, stage: str) -> None:
    await processing.request_processing(
        report, report.resolver, doc_id="doc", from_stage=stage,  # type: ignore[arg-type]
        only={stage})


async def test_what_a_step_needs_is_made_again_if_it_is_free(report: Processed) -> None:
    await overtaken(report, "chunks")
    report.stages["after"] = Stage("after", "index")
    report.registry.register(report.stages["after"])
    report.resolver = DagResolver(report.registry.all())
    await request_alone(report, "after")
    await report.drain()
    assert report.states("after") == ["failed", "done"]
    assert report.runs[-1].plan == ["index", "after"]
    assert report.runs[-1].outcome == "complete"


async def test_what_a_step_needs_is_not_paid_for_unasked(report: Processed) -> None:
    await overtaken(report, "ast")
    await request_alone(report, "chunks")
    await report.drain()
    assert report.calls("semantic") == [1]
    assert report.ended_as("chunks") == "outdated_input"
    assert report.runs[-1].plan == ["chunks"]
    assert report.runs[-1].gaps == {"chunks": {"not_made": True}}
