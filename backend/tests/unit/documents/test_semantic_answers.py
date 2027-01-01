"""The real `semantic` step over saved answers: what its next attempt asks, and when one is
the last. Over the in-memory worker of test_run_step.py."""

from collections.abc import Callable

import pytest

from fdi.modules.documents import DagResolver
from fdi.modules.documents.domain.semantic import CHECK_HEADING, ClassifyResult
from fdi.modules.documents.pipeline.failures import BreakerRules, RetryRules, Service
from fdi.modules.documents.pipeline.filling import can_be_filled
from fdi.modules.documents.pipeline.registry import StageRegistry
from fdi.modules.documents.stages.semantic import SemanticStage
from fdi.shared.llm.pricing import LlmCallUsage
from tests.unit.documents.conftest import Health
from tests.unit.documents.test_failures import from_openai, given_up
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


def failing(why: str, *headings: str) -> Callable[[str], str]:
    """Every call fails, or those for `headings`."""
    def reply(heading: str) -> str:
        if not headings or heading in headings:
            raise given_up(why)
        return "NOTES"
    return reply


class Labelled(Worker):
    """ast -> semantic."""

    def __init__(self) -> None:
        super().__init__()
        self.ast = Stage("ast")
        self.registry = StageRegistry()
        self.registry.register(self.ast)
        self.registry.register(SemanticStage())
        self.resolver = DagResolver(self.registry.all())
        self.client = Labels()
        self.services = {"semantic": self.client}

    def sections(self, count: int) -> None:
        self.ast.output = {"sections": [
            {"heading": f"S{n}", "paragraphs": []} for n in range(count)]}

    def ended_as(self) -> list[str | None]:
        return [s.error_kind or s.status for s in self.steps if s.stage_name == "semantic"]


@pytest.fixture
async def report(
    request: pytest.FixtureRequest, worker: Worker  # noqa: F811  -- for its patches
) -> Labelled:
    """`semantic` is due. A parameter is the number of its sections."""
    report = Labelled()
    report.sections(getattr(request, "param", 4))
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
    assert report.ended_as() == ["done"] and step.gaps == {
        "sections": ["S0"], "invalid_answers": 1}
    assert not can_be_filled(step.gaps), "a Retry would read the same reply again"


@pytest.mark.parametrize(("earlier", "reason", "ends"), [
    ("rate_limited", "timeout", ["unavailable", "queued"]),
    ("rate_limited", "rate_limited", ["done"]),
    ("timeout", "timeout", ["done"])])
async def test_an_attempt_is_the_last_only_for_the_kind_that_is_used_up(
    report: Labelled, earlier: str, reason: str, ends: list[str]
) -> None:
    report.client.reply = failing(earlier, "S1")
    for _ in range(4):
        await report.deliver("semantic", rules=NO_BREAKERS)
    report.client.reply = failing(reason, "S1")
    await report.deliver("semantic", rules=NO_BREAKERS)
    assert report.ended_as()[4:] == ends


async def test_only_an_answer_of_this_attempt_shows_that_azure_is_there(
    report: Labelled, health: Health
) -> None:
    """The others were answered in the first attempt, which also counts as one."""
    report.client.reply = failing("timeout", "S3")
    await report.deliver("semantic")
    report.client.reply = failing("timeout")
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


# --- an outage never becomes a gap (spec §6.1) ----------------------------------------------


async def try_on(report: Worker, health: Health, stage: str = "semantic") -> None:
    """Deliver `stage`, as the test of Azure while that is away, until it has ended, at
    most 20 times."""
    for _ in range(20):
        if stage not in report.queued():
            return
        if health.state(LLM) != "closed":
            health.now = health.rows[LLM].retry_at
            assert await health.take_test(LLM, report.id_of(stage))
        await report.deliver(stage)


def attempts(report: Worker, stage: str = "semantic") -> list[int]:
    return [s.attempt for s in report.steps if s.stage_name == stage]


async def test_one_stubborn_section_does_not_stop_a_report(
    report: Labelled, health: Health
) -> None:
    """Nobody else uses Azure, and the other answers are saved: so the step asks for a sign
    that Azure is there. Each of these attempts counts, and the last ends with a gap."""
    report.client.reply = failing("timeout", "S1")
    await try_on(report, health)
    assert attempts(report) == [1, 2, 3, 4, 5] and report.ended_as()[-1] == "done"
    assert report.steps[-1].gaps == {"sections": ["S1"]}
    assert report.client.asked == ["S0", "S1", "S2", "S3"] + ["S1", CHECK_HEADING] * 4
    assert len(report.answers) == 3, "the sign is no answer of the Report"
    semantic = len(report.charges) - 1  # without that of `ast`
    assert semantic == (3 + 4) + 5, "but it is paid for; the failed calls are on record too"
    assert health.state(LLM) == "closed"


async def test_two_stubborn_sections_stop_their_own_report_only(
    report: Labelled, health: Health
) -> None:
    """More than 4 sections bear. Azure answers, so the others need not wait for it."""
    report.client.reply = failing("timeout", "S1", "S2")
    await try_on(report, health)
    assert attempts(report) == [1, 2, 3, 4, 5] and report.ended_as()[-1] == "unavailable"


@pytest.mark.parametrize("report", [60], indirect=True)  # which bear 3 failures
async def test_three_stubborn_sections_apart_become_gaps(
    report: Labelled, health: Health
) -> None:
    """From the second attempt on only saved answers lie between them, so they fail in a
    row. But Azure answers the check, so it is no outage."""
    report.client.reply = failing("timeout", "S5", "S30", "S55")
    await try_on(report, health)
    assert attempts(report) == [1, 2, 3, 4, 5] and report.ended_as()[-1] == "done"
    assert report.steps[-1].gaps == {"sections": ["S5", "S30", "S55"]}
    assert report.client.asked[60:] == ["S5", "S30", "S55", CHECK_HEADING] * 4


async def test_no_check_is_made_when_the_worker_lacks_memory(report: Labelled) -> None:
    def reply(heading: str) -> str:
        if heading == "S3":
            raise MemoryError
        return "NOTES"

    report.client.reply = reply
    await report.deliver("semantic")
    assert report.ended_as()[0] == "resource"
    assert CHECK_HEADING not in report.client.asked


async def test_a_check_that_fails_is_on_record_as_a_failed_call(report: Labelled) -> None:
    report.client.reply = failing("timeout", "S3", CHECK_HEADING)
    await report.deliver("semantic")
    assert report.client.asked[3:] == ["S3", CHECK_HEADING]
    assert len(report.charges) - 1 == 3 + 2  # without that of `ast`


@pytest.mark.parametrize("away_from", [2, 5])
async def test_an_outage_with_one_section_left_is_waited_out(
    report: Labelled, health: Health, away_from: int
) -> None:
    def reply(heading: str) -> str:
        if heading == "S1" or attempts(report)[-1] >= away_from:
            raise given_up("timeout")
        return "NOTES"

    report.client.reply = reply
    await try_on(report, health)
    assert report.queued() == ["semantic"], "it waits, and the relay stops it after a day"
    assert attempts(report)[-1] <= max(3, away_from) and health.state(LLM) == "open"

    report.client.reply = lambda heading: "NOTES"
    await try_on(report, health)
    assert report.ended_as()[-1] == "done" and report.steps[-1].gaps is None


@pytest.mark.parametrize("report", [60], indirect=True)  # which bear 3 failures
async def test_a_refusal_is_a_sign_too(report: Labelled, health: Health) -> None:
    """One section always fails, and one is always refused. That must not go on for ever."""
    def reply(heading: str) -> str:
        if heading in ("S1", "S2"):
            raise given_up("timeout") if heading == "S1" else from_openai(400)
        return "NOTES"

    report.client.reply = reply
    await try_on(report, health)
    assert attempts(report) == [1, 2, 3, 4, 5]
    assert report.steps[-1].gaps == {"sections": ["S1", "S2"]}
    assert CHECK_HEADING not in report.client.asked


async def test_without_breakers_no_sign_is_asked_for(report: Labelled) -> None:
    report.client.reply = failing("timeout", "S1")
    for _ in range(5):
        await report.deliver("semantic", rules=NO_BREAKERS)
    assert report.steps[-1].gaps == {"sections": ["S1"]}
    assert CHECK_HEADING not in report.client.asked


async def test_a_retry_asks_only_for_the_sections_that_are_missing(report: Labelled) -> None:
    def refuse(heading: str) -> str:
        if heading == "S2":
            raise from_openai(400)
        return "NOTES"

    report.client.reply = refuse
    await report.deliver("semantic")
    report.client.reply = lambda heading: "NOTES"
    report.client.asked.clear()
    await report.request("semantic")
    await report.deliver("semantic")
    assert report.client.asked == [], "asking for the step again leaves the gap"
    await report.request("semantic", retry=True)
    await report.deliver("semantic")
    assert report.client.asked == ["S2"]
    gaps = [s.gaps for s in report.steps if s.stage_name == "semantic"]
    assert gaps == [{"sections": ["S2"]}, {"sections": ["S2"]}, None]
