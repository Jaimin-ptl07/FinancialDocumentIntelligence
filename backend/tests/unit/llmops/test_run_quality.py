"""Run-quality scores (O5, fdi.modules.llmops.domain.run_quality): each score for hand-built
outcomes, and the names and types Langfuse's score configs expect."""

from fdi.modules.agents.infrastructure.langfuse_api import SCORE_CONFIGS
from fdi.modules.llmops.domain.run_quality import TaskFacts, as_record, scores


def _by_name(result: dict[str, object], tasks: list[TaskFacts] | None = None,
             invocations: list[str] | None = None, stop: str | None = None
             ) -> dict[str, float | str | None]:
    return as_record(scores(result, tasks or [], invocations or [], stop_reason=stop))


def test_run_quality_scores() -> None:
    result = {"kind": "answer", "policy_replaced": True, "claims": [
        {"status": "verified"}, {"status": "verified"}, {"status": "unsupported"},
        {"status": "contradicted"}]}
    tasks = [TaskFacts("research", "completed", 0),             # answered from memory
             TaskFacts("research", "completed", 3, json_dropped=True),
             TaskFacts("analytics", "completed", 2, truncated=True),
             TaskFacts("verification", "completed", 0),         # not a lookup task
             TaskFacts("research", "cancelled", 0)]             # stopped, not finished
    got = _by_name(result, tasks, ["completed", "failed", "rejected", "completed"])
    assert got == {"verified_ratio": 0.5, "claims_total": 4.0, "policy_replaced": 1.0,
                   "zero_tool_tasks": 1.0, "json_dropped": 1.0, "budget_truncated": 1.0,
                   "stop_reason": "none", "outcome_kind": "answer", "tool_failures": 2.0}


def test_budget_truncated_on_a_run_that_reports_completed() -> None:
    """The honesty gap #106 closes: the score says the research was cut
    short even when nothing else about the run does."""
    got = _by_name({"kind": "answer", "claims": []},
                   [TaskFacts("research", "completed", 8, truncated=True)])
    assert got["budget_truncated"] == 1.0 and got["stop_reason"] == "none"


def test_scores_with_nothing_to_score() -> None:
    got = _by_name({"kind": "clarification"}, stop="max_tool_calls")
    assert got["verified_ratio"] is None  # no claims: not applicable, not 0
    assert got["claims_total"] == 0.0 and got["policy_replaced"] == 0.0
    assert got["outcome_kind"] == "clarification" and got["stop_reason"] == "max_tool_calls"
    assert _by_name({})["outcome_kind"] is None  # a graph with no answer kind


def test_names_and_types_match_the_langfuse_score_configs() -> None:
    made = scores({"kind": "answer"}, [], [])
    assert [(s.name, s.data_type) for s in made] == [
        (c.name, c.data_type) for c in SCORE_CONFIGS]
    categories = {c.name: set(c.categories) for c in SCORE_CONFIGS if c.categories}
    assert set(as_record(made)) == {c.name for c in SCORE_CONFIGS}
    for s in made:
        if s.data_type == "CATEGORICAL" and s.value is not None:
            assert s.value in categories[s.name]
