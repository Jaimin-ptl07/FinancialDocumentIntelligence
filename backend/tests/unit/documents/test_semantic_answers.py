"""The real `semantic` step over saved answers: what its next attempt asks, and when one is
the last. Over the in-memory worker of test_run_step.py."""

from collections.abc import Callable

import pytest

from fdi.modules.documents import DagResolver
from fdi.modules.documents.domain.semantic import ClassifyResult
from fdi.modules.documents.pipeline.failures import BreakerRules, RetryRules, Service
from fdi.modules.documents.pipeline.registry import StageRegistry
from fdi.modules.documents.stages.semantic import SemanticStage
from fdi.shared.llm.pricing import LlmCallUsage
from tests.unit.documents.conftest import Health
from tests.unit.documents.test_failures import given_up
from tests.unit.documents.test_run_step import Stage, Worker, worker  # noqa: F401

NO_BREAKERS = RetryRules(breakers=BreakerRules(enabled=False))
LLM = Service.AZURE_OPENAI


class Killed(BaseException):
    """The worker is gone: no handler runs."""


class Labels:
    """A `SemanticClient`. `reply` gives the label for a heading, or raises."""

    def __init__(self) -> None:
        self.asked: list[str] = []
        self.reply: Callable[[str], str] = lambda heading: "NOTES"

    def classify(self, heading: str, text: str, *, meta: object, system: str) -> ClassifyResult:
        self.asked.append(heading)
        return ClassifyResult(self.reply(heading), LlmCallUsage("m", 1, 1, 1))


class Labelled(Worker):
    """ast -> semantic, with the sections S0 to S3."""

    def __init__(self) -> None:
        super().__init__()
        ast = Stage("ast")
        ast.output = {"sections": [{"heading": f"S{n}", "paragraphs": []} for n in range(4)]}
        self.registry = StageRegistry()
        self.registry.register(ast)
        self.registry.register(SemanticStage())
        self.resolver = DagResolver(self.registry.all())
        self.client = Labels()
        self.services = {"semantic": self.client}

    def ended_as(self) -> list[str | None]:
        return [s.error_kind or s.status for s in self.steps if s.stage_name == "semantic"]


@pytest.fixture
async def report(worker: Worker) -> Labelled:  # noqa: F811  -- for its patches
    report = Labelled()
    worker.lease.worker = report
    report.lease = worker.lease
    await report.request("ast")
    await report.deliver("ast")
    return report


async def test_a_reply_that_is_no_label_is_not_paid_for_again(report: Labelled) -> None:
    def reply(heading: str) -> str:
        if heading == "S2" and report.client.asked.count("S2") == 1:
            raise Killed
        return "no label" if heading == "S0" else "NOTES"

    report.client.reply = reply
    with pytest.raises(Killed):
        await report.deliver("semantic")
    step = await report.get_step(report.id_of("semantic"))
    assert step is not None
    step.status = "queued"  # as after the sweep
    await report.deliver("semantic")
    assert report.client.asked == ["S0", "S1", "S2", "S2", "S3"]
    assert report.ended_as() == ["done"] and step.gaps == {"sections": ["S0"]}


@pytest.mark.parametrize(("earlier", "reason", "ends"), [
    ("rate_limited", "timeout", ["unavailable", "queued"]),
    ("rate_limited", "rate_limited", ["done"]),
    ("timeout", "timeout", ["done"])])
async def test_an_attempt_is_the_last_only_for_the_kind_that_is_used_up(
    report: Labelled, earlier: str, reason: str, ends: list[str]
) -> None:
    def failing(why: str) -> Callable[[str], str]:
        def reply(heading: str) -> str:
            if heading == "S1":
                raise given_up(why)
            return "NOTES"
        return reply

    report.client.reply = failing(earlier)
    for _ in range(4):
        await report.deliver("semantic", rules=NO_BREAKERS)
    report.client.reply = failing(reason)
    await report.deliver("semantic", rules=NO_BREAKERS)
    assert report.ended_as()[4:] == ends


async def test_only_an_answer_of_this_attempt_shows_that_azure_is_there(
    report: Labelled, health: Health
) -> None:
    """The others were answered in the first attempt, which also counts as one."""
    def busy(heading: str) -> str:
        if heading == "S3":
            raise given_up("timeout")
        return "NOTES"

    report.client.reply = busy
    await report.deliver("semantic")
    assert [s.attempt for s in report.steps if s.stage_name == "semantic"] == [1, 2]
    health.open(LLM, test_in=0)
    await health.take_test(LLM, report.id_of("semantic"))
    await report.deliver("semantic")
    assert health.state(LLM) == "open", "saved answers close nothing"
    assert [s.attempt for s in report.steps if s.stage_name == "semantic"] == [1, 2, 2]

    report.client.reply = lambda heading: "NOTES"
    health.rows[LLM].retry_at = 0
    await health.take_test(LLM, report.id_of("semantic"))
    await report.deliver("semantic")
    assert health.state(LLM) == "closed" and report.ended_as()[-1] == "done"
