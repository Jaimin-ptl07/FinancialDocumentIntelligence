"""SemanticStage must not turn a failing classifier into a cached artifact (#58).

A failed classify() degrades its section to OTHER. A handful of those is a
content-filter false positive on a big filing; a run where most calls fail is
an outage (auth, quota, network, wrong deployment), and caching THAT artifact
labels every section OTHER forever -- run_stage only recomputes on a missing
artifact key. So past a threshold the stage raises (no artifact is stored, a
re-dispatch recomputes); below it the artifact records how many degraded."""

import asyncio
from collections.abc import Mapping

import pytest
import structlog

from fdi.infrastructure.llm.model_policy import ModelCallFailed
from fdi.modules.documents import FailureKind, StageContext
from fdi.modules.documents.domain.semantic import ClassifyResult, SectionType
from fdi.modules.documents.pipeline.failures import classify
from fdi.modules.documents.stages.semantic import SemanticClassificationError, SemanticStage
from fdi.modules.jobs import LeaseLost
from fdi.shared.llm.paid import CallsFailed, DirectCalls
from fdi.shared.llm.usage import UsageAccumulator
from tests.unit.documents.test_failures import from_openai, given_up


class _FailingClient:
    """Raises for headings in `failing` (or for every heading when None)."""

    def __init__(self, failing: set[str] | None,
                 errors: Mapping[str, Exception] | None = None) -> None:
        self._failing = failing
        self._errors = errors or {}
        self.calls = 0

    def classify(self, heading: str, text: str, *,
                 meta: object = None, system: str = "") -> ClassifyResult:
        self.calls += 1
        if heading in self._errors:
            raise self._errors[heading]
        if self._failing is None or heading in self._failing:
            raise RuntimeError("simulated provider failure")
        return ClassifyResult(label=SectionType.BALANCE_SHEET.value)


def _ast(n: int) -> dict[str, object]:
    return {
        "sections": [
            {"heading": f"S{i}", "paragraphs": [f"body {i}"]} for i in range(n)
        ]
    }


def _run(ast: Mapping[str, object], client: _FailingClient) -> object:
    async def read_artifact(doc_id: str, stage: str) -> object:
        assert stage == "ast"
        return ast

    ctx = StageContext(
        doc_id="doc-1",
        read_artifact=read_artifact,
        services={"semantic": client, "usage": UsageAccumulator()},
    )
    return asyncio.run(SemanticStage().run(ctx))


def test_every_call_failing_raises_instead_of_labelling_everything_other() -> None:
    # 40 sections tolerate 2 failures; the 3rd proves an outage, so the stage
    # stops calling a provider that is not answering instead of making 37 more.
    client = _FailingClient(failing=None)
    with pytest.raises(SemanticClassificationError, match="3 of 40"):
        _run(_ast(40), client)
    assert client.calls == 3


def test_a_single_section_document_whose_only_call_fails_raises() -> None:
    with pytest.raises(SemanticClassificationError) as raised:
        _run(_ast(1), _FailingClient(failing=None))
    assert isinstance(raised.value.__cause__, RuntimeError), "it says what kind of failure"


@pytest.mark.parametrize("sections", [2, 20])
def test_an_outage_decides_over_a_refused_section_that_failed_after_it(sections: int) -> None:
    """Both past the tolerance and when every call failed. A refusal is not tried again."""
    outage = ModelCallFailed("timeout", 4)
    client = _FailingClient(failing=set(), errors={"S0": outage, "S1": ValueError("400")})
    with pytest.raises(SemanticClassificationError) as raised:
        _run(_ast(sections), client)
    assert raised.value.__cause__ is outage


def test_failures_over_five_percent_raise() -> None:
    # 100 sections: 5 failures is the most tolerated, 6 is an outage signal.
    failing = {f"S{i}" for i in range(6)}
    with pytest.raises(SemanticClassificationError, match="6 of 100"):
        _run(_ast(100), _FailingClient(failing=failing))


def test_a_few_failures_degrade_to_other_and_are_counted() -> None:
    failing = {f"S{i}" for i in range(5)}
    body = _run(_ast(100), _FailingClient(failing=failing))

    assert isinstance(body, dict)
    assert body["failed_sections"] == 5
    types = {s["heading"]: s["type"] for s in body["sections"]}
    assert len(types) == 100
    assert all(types[h] == "OTHER" for h in failing)
    assert sum(t == "BALANCE_SHEET" for t in types.values()) == 95


def test_one_failure_on_a_small_document_is_tolerated() -> None:
    # A single content-filter rejection must not block a short report: the
    # floor is one tolerated failure, as long as not every call failed.
    body = _run(_ast(3), _FailingClient(failing={"S1"}))
    assert isinstance(body, dict)
    assert body["failed_sections"] == 1


def test_a_healthy_run_records_zero_failures() -> None:
    body = _run(_ast(3), _FailingClient(failing=set()))
    assert isinstance(body, dict)
    assert body["failed_sections"] == 0


def test_a_document_with_no_sections_does_not_raise() -> None:
    body = _run({"sections": []}, _FailingClient(failing=None))
    assert isinstance(body, dict)
    assert body["failed_sections"] == 0
    assert body["sections"] == []


# --- refused, failing for now, and out of service (E2 spec §6.1) -------------------------


class _Scripted:
    """Raises the error given for a heading; a label otherwise."""

    def __init__(self, errors: Mapping[str, Exception], label: str = "NOTES") -> None:
        self.errors, self.label = errors, label
        self.asked: list[str] = []

    def classify(self, heading: str, text: str, *,
                 meta: object = None, system: str = "") -> ClassifyResult:
        self.asked.append(heading)
        if heading in self.errors:
            raise self.errors[heading]
        return ClassifyResult(label=self.label)


def _attempt(client: _Scripted, n: int = 40, *, final: bool) -> dict[str, object]:
    usage = UsageAccumulator()
    calls = DirectCalls(usage)
    calls.is_last_attempt = lambda kind: final  # type: ignore[method-assign]

    async def read_artifact(doc_id: str, stage: str) -> object:
        return _ast(n)

    body = asyncio.run(SemanticStage().run(StageContext(
        doc_id="doc-1", read_artifact=read_artifact,
        services={"semantic": client, "usage": usage, "paid_calls": calls})))
    assert isinstance(body, dict)
    return body


REFUSED = from_openai(400)
BUSY = given_up("timeout")


def test_a_refused_section_is_a_named_gap() -> None:
    body = _attempt(_Scripted({"S3": REFUSED}), final=False)
    assert body["failed_sections"] == 1
    assert SemanticStage().gaps(body) == {"sections": ["S3"]}


def test_a_body_without_failures_is_what_it_always_was() -> None:
    body = _attempt(_Scripted({}), n=1, final=False)
    assert body == {
        "schema_version": 2, "failed_sections": 0,
        "sections": [{"heading": "S0", "type": "NOTES", "paragraph_count": 1}]}
    assert SemanticStage().gaps(body) is None


def test_a_result_from_before_gaps_were_named_says_how_many() -> None:
    assert SemanticStage().gaps({"failed_sections": 2}) == {"sections": [], "unnamed": 2}


def test_a_section_that_fails_for_now_is_tried_again_after_the_others() -> None:
    client = _Scripted({"S3": BUSY})
    with pytest.raises(CallsFailed) as raised:
        _attempt(client, final=False)
    assert len(client.asked) == 40, "the others are answered, and saved"
    assert classify(raised.value, "semantic").kind is FailureKind.UNAVAILABLE


def test_a_section_that_still_fails_on_the_last_attempt_is_a_gap() -> None:
    body = _attempt(_Scripted({"S3": BUSY}), final=True)
    assert SemanticStage().gaps(body) == {"sections": ["S3"]}


@pytest.mark.parametrize("final", [False, True])
def test_an_outage_never_becomes_a_gap(final: bool) -> None:
    """100 sections would bear 5 failures."""
    client = _Scripted({f"S{i}": BUSY for i in range(100)})
    with pytest.raises(CallsFailed) as raised:
        _attempt(client, n=100, final=final)
    assert len(client.asked) == 3
    assert classify(raised.value, "semantic").kind is FailureKind.UNAVAILABLE


def test_too_many_refusals_stop_the_step_for_good() -> None:
    with pytest.raises(SemanticClassificationError, match="3 of 40") as raised:
        _attempt(_Scripted({f"S{i}": REFUSED for i in range(40)}), final=False)
    assert classify(raised.value, "semantic").kind is FailureKind.REFUSED


def test_an_answer_that_is_no_label_is_a_gap_and_is_not_logged() -> None:
    client = _Scripted({}, label="SECRET TEXT")
    with structlog.testing.capture_logs() as logs, pytest.raises(
            SemanticClassificationError) as raised:
        _attempt(client, final=True)
    assert "SECRET TEXT" not in repr(logs) + repr(raised.value)


def test_what_goes_wrong_around_a_call_is_no_failed_section() -> None:
    """The lease is lost, or the answer could not be saved."""
    class Lost(DirectCalls):
        def call(self, **_: object) -> object:  # type: ignore[override]
            raise LeaseLost("lost")

    async def read_artifact(doc_id: str, stage: str) -> object:
        return _ast(40)

    usage = UsageAccumulator()
    with pytest.raises(LeaseLost):
        asyncio.run(SemanticStage().run(StageContext(
            doc_id="doc-1", read_artifact=read_artifact,
            services={"semantic": _Scripted({}), "usage": usage, "paid_calls": Lost(usage)})))
