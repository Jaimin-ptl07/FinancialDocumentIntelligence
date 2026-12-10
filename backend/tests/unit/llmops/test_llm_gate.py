"""The eval gate's pure core: operation map, strict regression, staleness."""

from __future__ import annotations

import pytest

from fdi.modules.llmops.domain.gate import (
    EVAL_FOR,
    PROMPT_OPERATION,
    EvalSide,
    KindScores,
    is_stale,
    regression,
)
from fdi.shared.llm.call import Operation

ALL_KINDS = ("fact_lookup", "calculation", "cross_company", "research", "unanswerable")


def _side(
    acc: float = 0.9, cit: float = 0.8, comp: float = 0.7, items: dict[str, bool] | None = None
) -> EvalSide:
    return EvalSide(
        per_kind={"fact_lookup": KindScores(acc, cit, comp)}, items=items or {"a": True}
    )


def test_equal_scores_pass() -> None:
    v = regression(_side(), _side())
    assert v.passed and v.drops == [] and v.regressed_items == []


def test_improvement_passes() -> None:
    assert regression(_side(), _side(acc=0.95)).passed


def test_any_metric_drop_fails() -> None:
    v = regression(_side(), _side(acc=0.89))
    assert not v.passed
    assert v.drops == ["fact_lookup.accuracy 0.90→0.89"]


@pytest.mark.parametrize("metric", ["citation_validity", "completion_rate"])
def test_other_metric_drops_fail(metric: str) -> None:
    kw = {"cit": 0.7} if metric == "citation_validity" else {"comp": 0.6}
    v = regression(_side(), _side(**kw))
    assert not v.passed and v.drops[0].startswith(f"fact_lookup.{metric} ")


def test_a_drop_never_reads_as_equal_values() -> None:
    """Carried from 4.1 review: 0.9001 -> 0.9 rounds to "0.90" both ways, so
    the drop string shows as many digits as it takes to tell them apart."""
    v = regression(_side(acc=0.9001), _side(acc=0.9))
    assert not v.passed
    (drop,) = v.drops
    before, after = drop.removeprefix("fact_lookup.accuracy ").split("→")
    assert before != after and float(before) > float(after)
    assert drop == "fact_lookup.accuracy 0.9001→0.9000"


def test_every_prompt_maps_to_an_operation() -> None:
    from fdi.workers.composition import ALL_PROMPTS

    assert {p.name for p in ALL_PROMPTS} == set(PROMPT_OPERATION)
    assert PROMPT_OPERATION["extract_unit"] is Operation.EXTRACT_FIELD
    assert PROMPT_OPERATION["research"] is Operation.RESEARCH_TURN
    assert PROMPT_OPERATION["research_report"] is Operation.REPORT_WRITE


def test_kind_missing_on_draft_fails() -> None:
    v = regression(_side(), EvalSide(per_kind={}, items={"a": True}))
    assert not v.passed and v.drops


def test_kind_only_on_draft_is_ignored() -> None:
    draft = EvalSide(
        per_kind={
            "fact_lookup": KindScores(0.9, 0.8, 0.7),
            "research": KindScores(0.0, 0.0, 0.0),
        },
        items={"a": True},
    )
    assert regression(_side(), draft).passed


def test_item_regression_fails_even_with_equal_totals() -> None:
    live = _side(items={"b": True, "a": False})
    draft = _side(items={"b": False, "a": True})
    v = regression(live, draft)
    assert not v.passed and v.drops == [] and v.regressed_items == ["b"]


def test_regressed_items_sorted() -> None:
    live = _side(items={"z": True, "a": True, "m": True})
    draft = _side(items={"z": False, "a": False, "m": True})
    assert regression(live, draft).regressed_items == ["a", "z"]


def test_item_missing_on_draft_is_a_regression() -> None:
    v = regression(_side(), EvalSide(per_kind=_side().per_kind, items={}))
    assert v.regressed_items == ["a"] and not v.passed


def test_every_operation_has_an_entry() -> None:
    assert set(EVAL_FOR) == set(Operation)


def test_review_only_operations_have_no_eval() -> None:
    for op in (Operation.SEMANTIC_CLASSIFY, Operation.EXTRACT_FIELD, Operation.EVAL_JUDGE,
               # R4 final review C1(a): no S1 item reaches them yet.
               Operation.REPORT_WRITE, Operation.ASK_TURN):
        assert EVAL_FOR[op] is None


def test_eval_subsets() -> None:
    for op in (
        Operation.UNDERSTAND, Operation.PLAN, Operation.RESEARCH_TURN,
        Operation.VERIFY_QUALITATIVE, Operation.SYNTHESIZE,
    ):
        plan = EVAL_FOR[op]
        assert plan is not None and plan.kind == "s1" and plan.subset == ALL_KINDS
    expected = {
        Operation.EXTRACTION_TURN: ("fact_lookup", "calculation"),
        Operation.ANALYTICS_TURN: ("calculation",),
        Operation.COMPARISON_TURN: ("cross_company",),
    }
    for op, subset in expected.items():
        plan = EVAL_FOR[op]
        assert plan is not None and plan.kind == "s1" and plan.subset == subset
    fog = EVAL_FOR[Operation.FOG_MAPPING]
    assert fog is not None and fog.kind == "fog" and fog.subset == ("TCS", "RIL", "REMC")


def test_s1_subsets_are_real_benchmark_kinds() -> None:
    from fdi.modules.evaluation.domain.benchmark import KINDS

    for plan in EVAL_FOR.values():
        if plan is not None and plan.kind == "s1":
            assert set(plan.subset) <= KINDS


def test_stale_when_live_moved_or_draft_edited() -> None:
    v = {"prompt": 3, "model": 1}
    assert not is_stale(v, {"prompt": 3, "model": 1}, "h", "h")
    assert is_stale(v, {"prompt": 4, "model": 1}, "h", "h")
    assert is_stale(v, {"prompt": 3}, "h", "h")
    assert is_stale(v, {"prompt": 3, "model": 1}, "h", "h2")
