"""The supervisor's scope for a turn, read in code rather than by the model
(F-AN-7, F-AN-8): relative periods against today and the Fiscal years FDI
holds for the Company, the previous turn's scope carried into a follow-up,
and whether a clarification the model asked for is settled. Pure; modelled
on the live L7 scenarios US-FAC-002, US-MTN-002, US-MTN-004, US-AMB-002."""

from collections.abc import Mapping, Sequence
from datetime import date

import pytest

from fdi.modules.research.supervisor.periods import (
    carried_scope,
    current_fiscal_year,
    resolve_fiscal_years,
    stated_years,
)
from fdi.modules.research.supervisor.scope import clarification_settled

TODAY = date(2026, 12, 13)  # FY2026-27 is running; its Report is not filed yet
TCS = {"tcs": ("Tata Consultancy Services Limited", ["FY2025-26", "FY2024-25"])}
REMC = {"remc": ("REMC Limited", ["FY2024-25"])}


def test_the_current_fiscal_year_runs_april_to_march() -> None:
    assert current_fiscal_year(date(2026, 12, 13)) == "FY2026-27"
    assert current_fiscal_year(date(2027, 3, 31)) == "FY2026-27"
    assert current_fiscal_year(date(2027, 4, 1)) == "FY2027-28"


def test_last_financial_year_is_the_latest_report_held_not_the_models_clock() -> None:
    """US-FAC-002: the model read "last financial year" as FY2023-24."""
    years, note = resolve_fiscal_years(
        "how much profit did tata consultancy services make last financial year after "
        "tax? consolidated numbers pls",
        understood=["FY2023-24"], carried=[], held=TCS, today=TODAY)
    assert years == ["FY2025-26"]
    assert note is not None and "FY2025-26" in note and "last financial year" in note


def test_latest_year_is_each_companys_own_latest_report() -> None:
    """US-MTN-002 turn 3: REMC's latest Report is FY2024-25, not the FY2025-26
    the conversation was about."""
    years, note = resolve_fiscal_years(
        "And REMC's, for its latest year?", understood=["FY2025-26"],
        carried=["FY2025-26"], held=REMC, today=TODAY)
    assert years == ["FY2024-25"]
    assert note is not None and "REMC Limited" in note


def test_this_year_without_a_filed_report_uses_the_latest_held_and_says_so() -> None:
    years, note = resolve_fiscal_years("TCS revenue this year?", understood=["FY2026-27"],
                                       carried=[], held=TCS, today=TODAY)
    assert years == ["FY2025-26"]
    assert note is not None and "FY2026-27" in note


def test_the_year_before_moves_back_from_the_carried_year() -> None:
    """US-MTN-004 turn 2: "What about the year before?" after FY2025-26."""
    years, note = resolve_fiscal_years("What about the year before?", understood=[],
                                       carried=["FY2025-26"], held=TCS, today=TODAY)
    assert years == ["FY2024-25"]
    assert note is not None and "FY2025-26" in note


def test_the_previous_year_with_nothing_carried_is_the_latest_completed_one() -> None:
    years, _ = resolve_fiscal_years("TCS's previous year profit?", understood=[],
                                    carried=[], held=TCS, today=TODAY)
    assert years == ["FY2025-26"]


def test_an_explicit_year_is_the_models_reading_untouched() -> None:
    years, note = resolve_fiscal_years("PAT for the year before FY2025-26?",
                                       understood=["FY2024-25"], carried=["FY2025-26"],
                                       held=TCS, today=TODAY)
    assert (years, note) == (["FY2024-25"], None)


def test_a_follow_up_naming_no_year_keeps_the_carried_one() -> None:
    """US-MTN-002 turn 2: "Now the same for Reliance." keeps FY2025-26."""
    years, note = resolve_fiscal_years("Now the same for Reliance.", understood=[],
                                       carried=["FY2025-26"], held={}, today=TODAY)
    assert (years, note) == (["FY2025-26"], None)


def test_the_models_years_win_over_the_carried_ones_when_no_phrase_is_relative() -> None:
    years, _ = resolve_fiscal_years("Calculate the growth percentage.",
                                    understood=["FY2024-25", "FY2025-26"],
                                    carried=["FY2024-25"], held=TCS, today=TODAY)
    assert years == ["FY2024-25", "FY2025-26"]


def test_the_previous_answers_scope_is_carried_not_a_clarifications() -> None:
    rows: list[tuple[str, Mapping[str, object] | None]] = [
        ("user", {"company_ids": ["pinned"]}),
        ("assistant", {"company_ids": ["tcs"], "fiscal_years": ["FY2025-26"],
                       "basis": "consolidated",
                       "companies": [{"company_id": "tcs", "name": "TCS"}]}),
        ("user", None),
        ("assistant", {}),  # a clarification resolves no scope
        ("user", None),
    ]
    assert carried_scope(rows) == {"company_ids": ["tcs"], "company_names": ["TCS"],
                                   "fiscal_years": ["FY2025-26"], "basis": "consolidated"}
    assert carried_scope([("user", {"company_ids": ["x"]})]) == {}
    assert carried_scope([]) == {}


def test_a_clarification_is_settled_by_a_resolved_or_carried_company() -> None:
    # US-AMB-002: "Show me Reliance's profit." names one Company that resolves.
    assert clarification_settled(companies=1, named=True, carried=False)
    # US-MTN-004 turn 3: the Company comes from the earlier turns.
    assert clarification_settled(companies=1, named=False, carried=True)
    # One Company pinned or hinted settles it too.
    assert clarification_settled(companies=1, named=False, carried=False)
    # No Company at all, or several pinned and none named: still ask.
    assert not clarification_settled(companies=0, named=False, carried=False)
    assert not clarification_settled(companies=2, named=False, carried=False)


def test_a_relative_period_the_models_years_already_hold_keeps_them_all() -> None:
    """A growth "over the previous year" needs both years, not only the one
    the phrase names."""
    years, note = resolve_fiscal_years("Growth over the previous year?",
                                       understood=["FY2024-25", "FY2025-26"],
                                       carried=["FY2025-26"], held=TCS, today=TODAY)
    assert (years, note) == (["FY2024-25", "FY2025-26"], None)


# --------------------------------------------------------------------------
# #137: a year reaches the scope only from the Invitee, never the model alone
# --------------------------------------------------------------------------


def _years(question: str, *, understood: list[str], carried: Sequence[str] = (),
           stated: Sequence[str] = (), held: Mapping[str, tuple[str, list[str]]] = TCS,
           ) -> tuple[list[str], str | None]:
    return resolve_fiscal_years(question, understood=understood, carried=list(carried),
                                held=held, today=TODAY, stated=stated)


def test_a_year_only_the_model_gave_is_replaced_by_the_latest_held_and_says_so() -> None:
    years, note = _years("standalone revenue of TCS", understood=["FY2023-24"])
    assert years == ["FY2025-26"]
    assert note is not None and "No year named" in note


def test_no_year_at_all_is_the_latest_held() -> None:
    assert _years("standalone revenue of TCS", understood=[])[0] == ["FY2025-26"]


def test_a_year_stated_earlier_in_the_conversation_is_kept() -> None:
    assert _years("and the profit?", understood=["FY2024-25"], stated=["FY2024-25"]) == (
        ["FY2024-25"], None)


def test_only_the_models_unstated_years_are_dropped() -> None:
    assert _years("and the profit?", understood=["FY2022-23", "FY2024-25"],
                  stated=["FY2024-25"])[0] == ["FY2024-25"]


def test_an_unstated_year_gives_way_to_the_carried_one() -> None:
    assert _years("Now the profit.", understood=["FY2023-24"], carried=["FY2024-25"]) == (
        ["FY2024-25"], None)


def test_a_question_over_several_years_keeps_the_models_reading_of_which() -> None:
    """The Invitee asked for a span: which years it means is the model's to
    read, and one FDI holds no Report of is reported as a gap."""
    three = ["FY2023-24", "FY2024-25", "FY2025-26"]
    assert _years("TCS revenue over the last three years", understood=three) == (three, None)
    assert _years("How has TCS's revenue grown?", understood=three) == (three, None)


def test_a_span_is_not_narrowed_to_one_year_and_invented_years_do_not_count() -> None:
    assert _years("What is the trend in TCS's revenue?", understood=[]) == ([], None)
    assert _years("What is the trend in TCS's revenue?", understood=["FY2018-19"]) == ([], None)


def test_with_no_company_there_is_no_latest_report_to_read() -> None:
    assert _years("Which companies pay dividends?", understood=["FY2023-24"], held={}) == (
        [], None)


@pytest.mark.parametrize(("text", "years"), [
    ("revenue in FY2024-25", {"FY2024-25"}),
    ("revenue in 2024\u201325", {"FY2024-25"}),
    ("revenue in 24-25", {"FY2024-25"}),
    ("revenue in fy 2024-2025", {"FY2024-25"}),
    # One calendar year may mean the Fiscal year ending or starting in it.
    ("revenue in FY25", {"FY2024-25", "FY2025-26"}),
    ("revenue in 2025", {"FY2024-25", "FY2025-26"}),
    ("from FY2022-23 to FY2024-25", {"FY2022-23", "FY2023-24", "FY2024-25"}),
    ("revenue of 1200 stores, 10-12 a day", set()),
    ("standalone revenue", set()),
])
def test_the_years_a_text_states(text: str, years: set[str]) -> None:
    assert set(stated_years([text])) == years


def test_the_reported_conversation_scopes_reliance_to_its_latest_year() -> None:
    """The conversation of #137, with the year the model invented."""
    question = ("Compare two companies' revenue from operations in their latest Fiscal year "
                "(TCS and Reliance; standalone revenue figures Reliance Industries)")
    ril = {"ril": ("Reliance Industries Limited", ["FY2025-26", "FY2024-25"])}
    assert _years(question, understood=["FY2023-24"], held=ril)[0] == ["FY2025-26"]
