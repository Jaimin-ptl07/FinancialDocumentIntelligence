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

from fdi.infrastructure.llm.model_policy import ModelCallFailed
from fdi.modules.documents import StageContext
from fdi.modules.documents.domain.semantic import ClassifyResult, SectionType
from fdi.modules.documents.stages.semantic import SemanticClassificationError, SemanticStage
from fdi.shared.llm.usage import UsageAccumulator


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
