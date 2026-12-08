"""Comparisons across Fiscal years and Companies (fdi.modules.facts.domain.comparison, S8):
S5's comparability rule judges every pair; a missing value or mixed bases is
`not_comparable` with the reason, never a misleading comparison."""

from datetime import date
from decimal import Decimal

import pytest

from fdi.modules.facts.domain.calculation import MetricResult, MetricStatus
from fdi.modules.facts.domain.comparison import (
    ComparisonError,
    Mode,
    Subject,
    SubjectValue,
    compare,
    order_subjects,
)


def _margin(company: str, fy: str, value: str | None, *, basis: str = "consolidated",
            end: date | None = None) -> SubjectValue:
    result = MetricResult(
        metric="pat_margin", company_id=company, fiscal_year=fy, basis=basis,
        status=MetricStatus.OK if value else MetricStatus.NOT_COMPUTABLE,
        value=Decimal(value) if value else None, unit="percent",
        formula="PATR / revenue x 100", inputs=(),
        period_end=end or date(int(fy[2:6]) + 1, 3, 31))
    return SubjectValue(Subject(company, fy, basis), result,
                        None if value else "missing_input")


def test_historical_is_one_company_oldest_first_peer_is_distinct_companies() -> None:
    a, b = Subject("c1", "FY2025-26"), Subject("c1", "FY2024-25")
    assert order_subjects(Mode.HISTORICAL, [a, b]) == [b, a]
    with pytest.raises(ComparisonError, match="ONE Company"):
        order_subjects(Mode.HISTORICAL, [a, Subject("c2", "FY2024-25")])
    with pytest.raises(ComparisonError, match="different Company"):
        order_subjects(Mode.PEER, [a, b])
    with pytest.raises(ComparisonError, match="between 2 and 10"):
        order_subjects(Mode.PEER, [a])


def test_comparable_years_carry_the_change() -> None:
    c = compare(Mode.HISTORICAL, "pat_margin",
                [_margin("c1", "FY2024-25", "19.11"), _margin("c1", "FY2025-26", "18.52")])
    (v,) = c.verdicts
    assert c.comparable and v.reasons == ()
    assert v.change == Decimal("-0.59") and v.change_percent == Decimal("-3.09")


def test_a_basis_mismatch_is_not_comparable_with_its_reason() -> None:
    c = compare(Mode.HISTORICAL, "pat_margin",
                [_margin("c1", "FY2024-25", "19.11"),
                 _margin("c1", "FY2025-26", "18.52", basis="standalone")])
    assert not c.comparable
    assert c.reasons == ("basis_mismatch:consolidated,standalone",)
    assert c.verdicts[0].change is None  # never a number for an incomparable pair


def test_a_missing_value_is_named_and_mixed_bases_still_reported() -> None:
    c = compare(Mode.HISTORICAL, "RFOGRS",
                [_margin("c1", "FY2024-25", "19.11"),
                 _margin("c1", "FY2025-26", None, basis="standalone")])
    assert not c.comparable
    assert c.reasons[0] == "basis_mismatch:consolidated,standalone"
    assert any(r.startswith("no_value:c1 FY2025-26 standalone (missing_input)")
               for r in c.reasons)


def test_peers_with_different_year_ends_are_not_comparable() -> None:
    c = compare(Mode.PEER, "pat_margin",
                [_margin("c1", "FY2025-26", "18.52"),
                 _margin("c2", "FY2025-26", "12.10", end=date(2025, 12, 31))])
    assert not c.comparable and c.reasons[0].startswith("period_end_mismatch:")
