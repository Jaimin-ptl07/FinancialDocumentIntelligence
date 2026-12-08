"""Comparisons across Fiscal years or Companies (S8, design §4.5). Pure.

A comparison is a measure -- a Concept (a Financial fact) or a Metric FDI
computes -- for two or more **subjects** (a Company x Fiscal year x basis):

* **historical** -- one Company across its Fiscal years, each consecutive
  pair (oldest first) judged;
* **peer** -- several Companies in the same Fiscal year, each against the
  first.

Whether two values may be compared is S5's comparability rule
(`fdi.modules.facts.domain.calculation.comparability`: same basis, same unit after
normalisation, no unresolved Restatement, comparable period ends). A subject
FDI has no value for makes every pair it is in `not_comparable`, with the
reason; mixed bases are a reason even then. Units are never converted here or
by a model: a currency value is compared through its normalised amount.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum

from fdi.modules.facts.domain.calculation import MetricResult, MetricStatus, comparability
from fdi.modules.facts.domain.financial_facts import FinancialFact


class Mode(StrEnum):
    HISTORICAL = "historical"
    PEER = "peer"


class ComparisonError(ValueError):
    pass


@dataclass(frozen=True)
class Subject:
    company_id: str
    fiscal_year: str
    basis: str = "consolidated"


@dataclass(frozen=True)
class SubjectValue:
    """One subject's value: a Financial fact or a Metric result, or why there
    is none (`gap`)."""

    subject: Subject
    item: FinancialFact | MetricResult | None = None
    gap: str | None = None

    @property
    def value(self) -> Decimal | None:
        if isinstance(self.item, FinancialFact):
            return self.item.value
        if isinstance(self.item, MetricResult):
            return self.item.value
        return None

    @property
    def unit(self) -> str:
        if isinstance(self.item, FinancialFact):
            return self.item.unit.label
        if isinstance(self.item, MetricResult):
            return self.item.unit
        return ""

    @property
    def normalised(self) -> Decimal | None:
        """A currency amount in absolute units; a percent or ratio as is."""
        if isinstance(self.item, FinancialFact):
            return self.item.normalised
        if isinstance(self.item, MetricResult):
            return self.item.normalised if self.item.normalised is not None else \
                self.item.value
        return None

    @property
    def available(self) -> bool:
        if isinstance(self.item, MetricResult):
            return self.item.status is MetricStatus.OK and self.item.value is not None
        return self.item is not None and self.value is not None


@dataclass(frozen=True)
class PairVerdict:
    a: int
    b: int
    comparable: bool
    reasons: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    change: Decimal | None = None          # b - a, in the values' own unit
    change_percent: Decimal | None = None  # (b - a) / |a| x 100, from normalised amounts


@dataclass(frozen=True)
class Comparison:
    mode: Mode
    measure: str
    values: tuple[SubjectValue, ...]
    verdicts: tuple[PairVerdict, ...] = field(default_factory=tuple)

    @property
    def comparable(self) -> bool:
        return bool(self.verdicts) and all(v.comparable for v in self.verdicts)

    @property
    def reasons(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(r for v in self.verdicts for r in v.reasons))


def order_subjects(mode: Mode, subjects: Sequence[Subject]) -> list[Subject]:
    """The subjects in the order they are compared, after checking the
    comparison is well formed: 2-10 distinct subjects; historical = one
    Company (oldest year first); peer = distinct Companies (given order: the
    first is the reference)."""
    if not 2 <= len(subjects) <= 10:
        raise ComparisonError("a comparison needs between 2 and 10 subjects")
    if len(set(subjects)) != len(subjects):
        raise ComparisonError("each subject may appear only once")
    if mode is Mode.HISTORICAL:
        if len({s.company_id for s in subjects}) != 1:
            raise ComparisonError("a historical comparison is of ONE Company; use peer mode "
                                  "to compare Companies")
        return sorted(subjects, key=lambda s: (s.fiscal_year, s.basis))
    if len({s.company_id for s in subjects}) != len(subjects):
        raise ComparisonError("a peer comparison needs a different Company per subject")
    return list(subjects)


def _pairs(mode: Mode, n: int) -> list[tuple[int, int]]:
    if mode is Mode.HISTORICAL:
        return [(i, i + 1) for i in range(n - 1)]
    return [(0, i) for i in range(1, n)]


def _change(a: SubjectValue, b: SubjectValue) -> tuple[Decimal | None, Decimal | None]:
    x, y = a.normalised, b.normalised
    if x is None or y is None or a.value is None or b.value is None:
        return None, None
    # Comparable values share one unit: the change reads in it.
    pct = ((y - x) / abs(x) * 100).quantize(Decimal("0.01")) if x != 0 else None
    return b.value - a.value, pct


def compare(mode: Mode, measure: str, values: Sequence[SubjectValue]) -> Comparison:
    """Judge every pair. Deterministic: rules, not judgement."""
    verdicts: list[PairVerdict] = []
    for i, j in _pairs(mode, len(values)):
        a, b = values[i], values[j]
        reasons: list[str] = []
        warnings: list[str] = []
        if a.subject.basis != b.subject.basis:
            reasons.append(f"basis_mismatch:{a.subject.basis},{b.subject.basis}")
        if mode is Mode.PEER and a.subject.fiscal_year != b.subject.fiscal_year:
            reasons.append(f"fiscal_year_mismatch:{a.subject.fiscal_year},"
                           f"{b.subject.fiscal_year}")
        for v in (a, b):
            if not v.available:
                s = v.subject
                reasons.append(f"no_value:{s.company_id} {s.fiscal_year} {s.basis}"
                               + (f" ({v.gap})" if v.gap else ""))
        if a.available and b.available:
            assert a.item is not None and b.item is not None
            verdict = comparability(a.item, b.item, same_period=mode is Mode.PEER)
            reasons += [r for r in verdict.reasons if r not in reasons]
            warnings += list(verdict.warnings)
        ok = not reasons
        delta, pct = _change(a, b) if ok else (None, None)
        verdicts.append(PairVerdict(i, j, ok, tuple(reasons), tuple(warnings), delta, pct))
    return Comparison(mode, measure, tuple(values), tuple(verdicts))
