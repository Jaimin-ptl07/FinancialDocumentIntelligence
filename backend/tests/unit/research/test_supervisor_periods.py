"""The supervisor's scope for a turn, read in code rather than by the model
(F-AN-7, F-AN-8): relative periods against today and the Fiscal years FDI
holds for the Company, the previous turn's scope carried into a follow-up,
and whether a clarification the model asked for is settled. Pure; modelled
on the live L7 scenarios US-FAC-002, US-MTN-002, US-MTN-004, US-AMB-002."""

from collections.abc import Mapping
from datetime import date

from fdi.modules.research.supervisor.periods import (
    carried_scope,
    current_fiscal_year,
    resolve_fiscal_years,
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
