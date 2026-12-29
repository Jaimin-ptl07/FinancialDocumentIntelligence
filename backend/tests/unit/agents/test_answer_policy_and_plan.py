"""The answer policy, plan validation and conversation memory (S7). Pure."""

from decimal import Decimal

import pytest

from fdi.modules.agents.domain.answer_policy import (
    enforce,
    not_verified_section,
    unverified_figures,
)
from fdi.modules.agents.domain.claims import Claim, ClaimKind, ClaimStatus
from fdi.modules.agents.domain.plan import (
    PlanError,
    PlannedTask,
    assemble_memory,
    plan_from_body,
    ready,
    single_task_plan,
    validate_plan,
)


def _c(value: str, status: ClaimStatus = ClaimStatus.VERIFIED, text: str = "") -> Claim:
    return Claim(claim_id=value, text=text or f"figure {value}", kind=ClaimKind.FIGURE,
                 value=value, status=status, reason="" if status is ClaimStatus.VERIFIED
                 else "value: the value does not appear in the Evidence")


def test_an_unverified_figure_never_reaches_the_answer() -> None:
    verified = [_c("2,67,021")]
    answer = "Revenue was ₹2,67,021 crore, up 5% [1]."
    outcome = enforce(answer, verified, lead="Scope -- ACME.")
    assert outcome.replaced
    assert outcome.offending == ("5",)
    assert "5%" not in outcome.text and "2,67,021" in outcome.text


def test_an_answer_using_only_verified_figures_stands_rounding_allowed() -> None:
    verified = [_c("2,67,021"), _c("18.2203")]
    answer = "Revenue was ₹2,67,021 crore [1] and the net margin about 18.2% [2] in FY2025-26."
    outcome = enforce(answer, verified)
    assert not outcome.replaced and outcome.text == answer


def test_figures_the_question_stated_are_allowed() -> None:
    assert unverified_figures("Is it above 10,000?", [], allowed=[Decimal("10000")]) == []


def test_no_verified_claim_means_an_honest_inconclusive_answer() -> None:
    outcome = enforce("Revenue was 9,99,999.", [])
    assert outcome.replaced and "could not verify" in outcome.text


def test_unverified_claims_are_listed_apart_with_why() -> None:
    claims = [_c("1"), _c("2", ClaimStatus.CONTRADICTED), _c("3", ClaimStatus.PENDING)]
    listed = not_verified_section(claims)
    assert [(x["claim_id"], x["status"]) for x in listed] == [
        ("2", "contradicted"), ("3", "inconclusive")]
    assert all(x["reason"] for x in listed)


# --- plans -----------------------------------------------------------------


def _t(key: str, *deps: str, specialist: str = "research") -> PlannedTask:
    return PlannedTask(key=key, specialist=specialist, description=f"do {key}",
                       depends_on=deps)


def test_a_valid_plan_runs_independent_tasks_in_parallel_within_the_limit() -> None:
    plan = validate_plan([_t("a"), _t("b"), _t("c"), _t("d", "a", "b")],
                         specialists=["research"], max_tasks=10)
    assert [t.key for t in ready(plan, done=[], max_parallel=2)] == ["a", "b"]
    assert [t.key for t in ready(plan, done=["a"], running=["b"], max_parallel=3)] == ["c"]
    assert [t.key for t in ready(plan, done=["a", "b", "c"], max_parallel=3)] == ["d"]


@pytest.mark.parametrize(("tasks", "fault"), [
    ([], "at least one"),
    ([_t("a", specialist="analytics")], "no specialist"),
    ([_t("a"), _t("a")], "unique"),
    ([_t("a", "z")], "unknown task"),
    ([_t("a", "b"), _t("b", "a")], "cycle"),
    ([_t(str(i)) for i in range(4)], "dispatch budget"),
])
def test_a_plan_that_cannot_run_is_refused_with_its_fault(tasks, fault) -> None:
    with pytest.raises(PlanError, match=fault):
        validate_plan(tasks, specialists=["research"], max_tasks=3)


def test_a_models_plan_is_read_leniently() -> None:
    parsed = plan_from_body({"tasks": [{"description": "find revenue"}, "junk",
                                       {"key": "x", "description": "y", "depends_on": ["t1"]}]})
    assert [(t.key, t.specialist, t.depends_on) for t in parsed] == [
        ("t1", "research", ()), ("x", "research", ("t1",))]
    assert plan_from_body(None) == []
    assert single_task_plan("q")[0].description == "q"


# --- memory ----------------------------------------------------------------


def test_memory_keeps_recent_messages_and_only_verified_claims() -> None:
    v = {"text": "Revenue 2,67,021", "status": "verified", "value": "2,67,021",
         "fiscal_year": "FY2025-26", "basis": "consolidated", "evidence_ids": ["d:f"]}
    nv = {**v, "text": "Margin 19.8", "status": "contradicted"}
    messages = [("user", f"q{i}", []) for i in range(10)] + [("assistant", "a", [v, nv, v])]
    memory = assemble_memory(messages, max_messages=4)
    assert [m.text for m in memory.messages] == ["q7", "q8", "q9", "a"]
    assert [c["text"] for c in memory.verified_claims] == ["Revenue 2,67,021"]
    assert memory.verified_claims[0]["evidence_ids"] == ["d:f"]
    assert assemble_memory([("user", "x" * 5_000, [])]).messages[0].text == "x" * 2_000


# --- gaps (#140) -------------------------------------------------------------


def test_no_verified_claim_with_gaps_states_the_gaps_and_what_fdi_holds() -> None:
    from fdi.modules.agents.domain.answer_policy import AnswerGap, Holding, render_answer

    text = render_answer(
        [], lead="Scope -- Company: Reliance Industries Limited.",
        gaps=[AnswerGap(company="Reliance Industries Limited",
                        concept="Revenue from operations", fiscal_year="FY2023-24",
                        basis="standalone", reason="no_report")],
        holdings=[Holding(company="Reliance Industries Limited", fiscal_years=(
            ("FY2024-25", ("consolidated", "standalone")),
            ("FY2025-26", ("consolidated",))))])
    assert "could not verify" not in text
    assert ("No standalone Revenue from operations for Reliance Industries Limited in "
            "FY2023-24") in text
    assert "no Report" in text
    assert "FY2024-25 (consolidated, standalone)" in text
    assert "FY2025-26 (consolidated)" in text
    # Plain facts, never figures: fiscal-year labels are not figures.
    assert unverified_figures(text, []) == []


@pytest.mark.parametrize(("reason", "says"), [
    ("no_report", "holds no Report"),
    ("not_processed", "not processed yet"),
    ("missed", "could not read"),
    ("not_found", "could not find"),
    ("not_reported", "add up without it"),
])
def test_each_gap_reason_is_said_plainly(reason: str, says: str) -> None:
    from fdi.modules.agents.domain.answer_policy import AnswerGap, render_answer

    text = render_answer([], gaps=[AnswerGap(company="ACME", concept="Profit after tax",
                                             fiscal_year="FY2024", basis="consolidated",
                                             reason=reason)])
    assert "No consolidated Profit after tax for ACME in FY2024" in text and says in text
    assert unverified_figures(text, []) == []


def test_fiscal_year_labels_are_not_figures_but_amounts_still_are() -> None:
    assert unverified_figures("FDI holds FY2024-25, FY2025-26, FY2024 and 2023-24.", []) == []
    assert unverified_figures("FDI holds FY2024-25; revenue was 1,234.", []) == [
        Decimal("1234")]


def test_verified_claims_render_as_before_even_with_gaps() -> None:
    from fdi.modules.agents.domain.answer_policy import AnswerGap, render_answer

    gap = AnswerGap(company="ACME", concept="Revenue from operations",
                    fiscal_year="FY2023-24", basis="standalone", reason="no_report")
    text = render_answer([_c("2,67,021")], gaps=[gap])
    assert text == "- figure 2,67,021 [1]"


def test_holdings_are_stated_even_for_a_company_with_no_reports() -> None:
    from fdi.modules.agents.domain.answer_policy import AnswerGap, Holding, render_answer

    text = render_answer([], gaps=[AnswerGap(company="ACME", concept="Revenue",
                                             fiscal_year="FY2023-24", basis="consolidated",
                                             reason="no_report")],
                         holdings=[Holding(company="ACME", fiscal_years=())])
    assert "FDI holds no Reports of ACME." in text


# --- why, when no tool reported a gap, and out of scope (F-AN-4) ------------


def test_a_year_or_basis_the_scope_asked_for_and_fdi_lacks_is_said_with_what_it_holds(
) -> None:
    from fdi.modules.agents.domain.answer_policy import Holding, Missing, render_answer

    tcs = Holding(company="TCS", fiscal_years=(("FY2024-25", ("consolidated",)),
                                               ("FY2025-26", ("consolidated",))))
    text = render_answer([], lead="Scope -- Company: TCS.",
                         missing=[Missing(company="TCS", fiscal_year="FY2027-28"),
                                  Missing(company="TCS", fiscal_year="FY2025-26",
                                          basis="standalone")],
                         holdings=[tcs])
    assert "could not verify" not in text
    assert "FDI holds no Report of TCS for FY2027-28." in text
    assert "TCS's FY2025-26 Report has no standalone statements." in text
    assert "FDI holds FY2024-25 (consolidated) and FY2025-26 (consolidated) for TCS." in text
    assert unverified_figures(text, []) == []


def test_with_nothing_missing_it_could_not_verify_but_still_says_what_fdi_holds() -> None:
    from fdi.modules.agents.domain.answer_policy import Holding, render_answer

    text = render_answer([], holdings=[Holding(company="TCS", fiscal_years=(
        ("FY2025-26", ("consolidated",)),))])
    assert "could not verify" in text
    assert "FDI holds FY2025-26 (consolidated) for TCS." in text


def test_a_tool_reported_gap_is_stated_before_anything_the_scope_lacks() -> None:
    from fdi.modules.agents.domain.answer_policy import AnswerGap, Missing, render_answer

    text = render_answer([], gaps=[AnswerGap(company="TCS", concept="Revenue",
                                             fiscal_year="FY2027-28", basis="consolidated",
                                             reason="no_report")],
                         missing=[Missing(company="TCS", fiscal_year="FY2027-28")])
    assert text.index("No consolidated Revenue") < text.index("FDI holds no Report of TCS")


def test_out_of_scope_says_why_and_what_fdi_holds_never_a_figure() -> None:
    from fdi.modules.agents.domain.answer_policy import Holding, Missing, out_of_scope_answer

    text = out_of_scope_answer(
        missing=[Missing(company="TCS", fiscal_year="FY2029-30")],
        holdings=[Holding(company="TCS", fiscal_years=(("FY2025-26", ("consolidated",)),))])
    # The limitation: historical Reports only -- no forecasts, no live market data.
    assert "forecast" in text and "live market data" in text and "share price" in text
    assert "FDI holds no Report of TCS for FY2029-30." in text
    assert "FDI holds FY2025-26 (consolidated) for TCS." in text
    assert unverified_figures(text, []) == []
    # A question naming no Company still gets the limitation.
    bare = out_of_scope_answer()
    assert "forecast" in bare and "FDI holds" not in bare
