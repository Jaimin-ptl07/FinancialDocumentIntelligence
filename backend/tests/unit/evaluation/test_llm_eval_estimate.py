"""`estimate_eval_inr` (registry R4): recent per-item cost x items x 2
sides, plus the judge x judged items x 2 when it is selected."""

import pytest

from fdi.modules.evaluation.services.llm_eval.common import RecentCosts
from fdi.modules.evaluation.services.llm_eval.start import estimate_eval_inr


def _plan(items: int, judged: int, include_judge: bool) -> dict[str, object]:
    return {"kind": "s1", "items": [f"i{n}" for n in range(items)],
            "judged_items": [f"i{n}" for n in range(judged)], "include_judge": include_judge}


def test_items_times_two_sides_at_the_mean_recent_cost() -> None:
    assert estimate_eval_inr(_plan(3, 0, False), RecentCosts([1.0, 3.0])) == 12.0


def test_the_judge_adds_only_when_selected() -> None:
    recent = RecentCosts([2.0], judge_inr=[0.5, 1.5])
    assert estimate_eval_inr(_plan(4, 2, False), recent) == 16.0
    assert estimate_eval_inr(_plan(4, 2, True), recent) == pytest.approx(16.0 + 2 * 2 * 1.0)


def test_no_history_counts_zero() -> None:
    assert estimate_eval_inr(_plan(5, 5, True), RecentCosts([], [])) == 0.0


def test_a_fog_plan_counts_its_reports() -> None:
    plan = {"kind": "fog", "items": ["TCS", "RIL", "REMC"], "judged_items": [],
            "include_judge": False}
    assert estimate_eval_inr(plan, RecentCosts([10.0])) == 60.0
