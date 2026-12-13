"""Arithmetic over Financial facts (F-AN-6): a derived figure -- a residual, a
cross-company total, an ad-hoc ratio -- is computed by FDI, exactly, from the
facts it names, and its formula travels with the Claim so verification can
recompute it. Pure: no model, no database."""

from decimal import Decimal

import pytest

from fdi.modules.agents.domain.formula import (
    Formula,
    Operand,
    Term,
    evaluate,
    is_formula,
    parse,
    render,
)
from fdi.shared.reporting_unit import ReportingUnit

CRORE = ReportingUnit("INR", Decimal("10000000"), "INR crore")
LAKH = ReportingUnit("INR", Decimal("100000"), "INR lakh")
USD = ReportingUnit("USD", Decimal("1000000"), "USD million")
UNKNOWN = ReportingUnit(None, Decimal(1), "unknown")

TCS, REMC = "6dcbd198-bfb6-4bb6-b168-f0f35af3f115", "c-remc"
FY = "FY2025-26"


def _t(concept: str, sign: int = 1, company: str = TCS, basis: str = "consolidated") -> Term:
    return Term(concept=concept, company_id=company, fiscal_year=FY, basis=basis, sign=sign)


def test_a_formula_renders_to_text_that_parses_back_to_it() -> None:
    f = Formula(numerator=(_t("PATR"),), denominator=(_t("TOTRNOTINR"),), percent=True)
    text = render(f)
    assert is_formula(text)
    assert text == (f"formula:+PATR({TCS},{FY},consolidated)"
                    f" / +TOTRNOTINR({TCS},{FY},consolidated) x 100")
    assert parse(text) == f
    diff = Formula(numerator=(_t("TOTRNOTINR"), _t("TOTEXP", -1)))
    assert parse(render(diff)) == diff


@pytest.mark.parametrize("text", [
    "net_profit_margin", "formula:", "formula:PATR", "formula:+PATR(a,b)",
    "formula:+PATR(c,FY2025-26,consolidated) / ", "formula:+PATR(c,FY2025-26,both)"])
def test_text_that_is_not_a_formula_does_not_parse(text: str) -> None:
    assert parse(text) is None


def test_a_difference_is_exact_and_in_its_inputs_unit() -> None:
    f = Formula(numerator=(_t("TOTRNOTINR"), _t("TOTEXP", -1)))
    out = evaluate(f, {_t("TOTRNOTINR").key: Operand(Decimal("271423"), CRORE),
                       _t("TOTEXP").key: Operand(Decimal("205936"), CRORE)})
    assert out.reasons == ()
    assert out.value == Decimal("65487")
    assert out.unit == "INR crore"


def test_a_ratio_as_a_percent_is_rounded_to_four_places() -> None:
    f = Formula(numerator=(_t("PATR"),), denominator=(_t("TOTRNOTINR"),), percent=True)
    out = evaluate(f, {_t("PATR").key: Operand(Decimal("49454"), CRORE),
                       _t("TOTRNOTINR").key: Operand(Decimal("271423"), CRORE)})
    assert (out.value, out.unit) == (Decimal("18.2203"), "percent")


def test_a_cross_company_total_adds_different_scales_exactly() -> None:
    f = Formula(numerator=(_t("PATR"), _t("PATR", company=REMC, basis="standalone")))
    out = evaluate(f, {_t("PATR").key: Operand(Decimal("49454"), CRORE),
                       _t("PATR", company=REMC, basis="standalone").key:
                           Operand(Decimal("7931.09"), LAKH)})
    # 7,931.09 lakh is 79.3109 crore: shown in the first input's unit.
    assert (out.value, out.unit) == (Decimal("49533.3109"), "INR crore")


def test_a_missing_input_is_named_never_filled() -> None:
    f = Formula(numerator=(_t("PBTR"), _t("PATR", -1)), denominator=(_t("PBTR"),),
                percent=True)
    out = evaluate(f, {_t("PATR").key: Operand(Decimal("49454"), CRORE)})
    assert out.value is None
    assert out.reasons == (f"missing_input:PBTR {TCS} {FY} consolidated",)


def test_inputs_that_cannot_be_combined_are_refused() -> None:
    f = Formula(numerator=(_t("A"), _t("B")))
    mixed = evaluate(f, {_t("A").key: Operand(Decimal(1), CRORE),
                         _t("B").key: Operand(Decimal(1), USD)})
    assert mixed.value is None and mixed.reasons == ("unit_mismatch:INR,USD",)
    unknown = evaluate(f, {_t("A").key: Operand(Decimal(1), CRORE),
                           _t("B").key: Operand(Decimal(1), UNKNOWN)})
    assert unknown.value is None and unknown.reasons == (f"unit_unknown:B {TCS} {FY}",)
    zero = evaluate(Formula(numerator=(_t("A"),), denominator=(_t("B"),)),
                    {_t("A").key: Operand(Decimal(1), CRORE),
                     _t("B").key: Operand(Decimal(0), CRORE)})
    assert zero.value is None and zero.reasons == ("zero_denominator",)
