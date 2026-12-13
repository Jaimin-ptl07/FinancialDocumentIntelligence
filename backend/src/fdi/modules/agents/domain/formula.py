"""Arithmetic over Financial facts (F-AN-6). Pure.

A derived figure an Invitee asks for that the Metric catalogue does not
name -- a residual ("total income less total expenses"), a total across
Companies, an ad-hoc share -- is computed here, exactly, from the Financial
facts it names. Never by a model.

A `Formula` is signed terms over facts (each naming its Company, Concept,
Fiscal year and basis), optionally divided by more terms, optionally as a
percent. It renders to one line of text (`render`) that a Claim carries as
its `metric`, and that verification parses back (`parse`) to recompute the
figure from the facts -- so a computed figure is checked like a catalogue
Metric is: by recomputation, never by finding it printed.

The rules are the Calculation engine's: a missing input is named, never
filled; inputs in different currencies or an unknown unit are refused; a
sum is shown in its first input's unit (mixed scales add exactly in
absolute units); a ratio is rounded to four places.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal, localcontext
from typing import Final

from fdi.shared.reporting_unit import ReportingUnit

PREFIX: Final = "formula:"
_PLACES: Final = Decimal("0.0001")
_BASES: Final = frozenset({"consolidated", "standalone"})
_TERM: Final = re.compile(
    r"([+-])([A-Za-z0-9_.-]{1,64})\(([^,()\s]{1,64}),(FY\d{4}(?:-\d{2})?),([a-z]{1,16})\)")
_SIDE: Final = re.compile(rf"^{_TERM.pattern}(?: {_TERM.pattern})*$")


@dataclass(frozen=True)
class Term:
    """One signed input: a Company's Concept in one Fiscal year and basis."""

    concept: str
    company_id: str
    fiscal_year: str
    basis: str
    sign: int = 1

    @property
    def key(self) -> tuple[str, str, str, str]:
        """The Financial fact it reads (`FinancialFact.key`'s order)."""
        return (self.company_id, self.concept, self.fiscal_year, self.basis)


@dataclass(frozen=True)
class Formula:
    numerator: tuple[Term, ...]
    denominator: tuple[Term, ...] = ()
    percent: bool = False

    @property
    def terms(self) -> tuple[Term, ...]:
        return self.numerator + self.denominator


@dataclass(frozen=True)
class Operand:
    """An input's value as printed, in its unit."""

    value: Decimal
    unit: ReportingUnit


@dataclass(frozen=True)
class FormulaResult:
    value: Decimal | None
    # "percent", "ratio", or a sum's unit label ("INR crore").
    unit: str
    reasons: tuple[str, ...] = ()


def is_formula(text: str | None) -> bool:
    return isinstance(text, str) and text.startswith(PREFIX)


def _term(t: Term) -> str:
    return f"{'-' if t.sign < 0 else '+'}{t.concept}({t.company_id},{t.fiscal_year},{t.basis})"


def render(f: Formula) -> str:
    out = PREFIX + " ".join(_term(t) for t in f.numerator)
    if f.denominator:
        out += " / " + " ".join(_term(t) for t in f.denominator)
    return out + (" x 100" if f.percent else "")


def _side(text: str) -> tuple[Term, ...] | None:
    if not _SIDE.match(text):
        return None
    terms = tuple(Term(concept=m[1], company_id=m[2], fiscal_year=m[3], basis=m[4],
                       sign=-1 if m[0] == "-" else 1) for m in _TERM.findall(text))
    return terms if all(t.basis in _BASES for t in terms) else None


def parse(text: str | None) -> Formula | None:
    """The Formula `render` wrote, or None for any other text."""
    if not is_formula(text):
        return None
    body = str(text)[len(PREFIX):]
    percent = body.endswith(" x 100")
    if percent:
        body = body[:-len(" x 100")]
    top, _, bottom = body.partition(" / ")
    numerator = _side(top)
    denominator = _side(bottom) if bottom else ()
    if not numerator or denominator is None or (" / " in body and not denominator):
        return None
    return Formula(numerator=numerator, denominator=denominator, percent=percent)


def _named(t: Term) -> str:
    return f"{t.concept} {t.company_id} {t.fiscal_year}"


def evaluate(f: Formula, operands: Mapping[tuple[str, str, str, str], Operand | None]
             ) -> FormulaResult:
    """The Formula's value from its inputs (keyed by `Term.key`). Total."""
    unit = "percent" if f.percent else ("ratio" if f.denominator else "")
    missing = [f"missing_input:{_named(t)} {t.basis}" for t in f.terms
               if operands.get(t.key) is None]
    if missing:
        return FormulaResult(None, unit, tuple(dict.fromkeys(missing)))
    got: dict[tuple[str, str, str, str], Operand] = {
        k: o for k, o in operands.items() if o is not None}
    reasons = [f"unit_unknown:{_named(t)}" for t in f.terms if not got[t.key].unit.known]
    currencies = {o.unit.currency for o in got.values() if o.unit.known}
    if len(currencies) > 1:
        reasons.append("unit_mismatch:" + ",".join(sorted(str(c) for c in currencies)))
    if reasons:
        return FormulaResult(None, unit, tuple(dict.fromkeys(reasons)))

    def total(terms: tuple[Term, ...]) -> Decimal:
        acc = Decimal(0)
        for t in terms:
            o = got[t.key]
            acc += o.value * o.unit.scale * t.sign
        return acc

    with localcontext() as ctx:
        ctx.prec = 40
        numerator = total(f.numerator)
        if not f.denominator:
            first = got[f.numerator[0].key]
            return FormulaResult(numerator / first.unit.scale, first.unit.label)
        denominator = total(f.denominator)
        if denominator == 0:
            return FormulaResult(None, unit, ("zero_denominator",))
        raw = numerator / denominator * (Decimal(100) if f.percent else Decimal(1))
    return FormulaResult(raw.quantize(_PLACES, rounding=ROUND_HALF_EVEN), unit)
