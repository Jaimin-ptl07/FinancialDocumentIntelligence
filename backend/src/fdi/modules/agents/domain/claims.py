"""Claims and their verification (S7, ADR-0012). Pure: no I/O, no model.

A **Claim** is one checkable statement inside an answer -- a figure ("ACME's
FY2025-26 consolidated revenue was ₹2,67,021 crore") or a qualitative
statement ("other income rose because treasury yields rose") -- tied to the
Evidence ids it rests on. The Research agent proposes Claims; the
Verification agent decides their status; only `verified` Claims reach the
answer (`fdi.modules.agents.domain.answer_policy`).

Verification of a FIGURE is a lookup, not an opinion. Each check below is a
pure function over what the pipeline read for the Claim's Evidence
(`EvidenceView`), the Financial fact for the same Company x Concept x Fiscal
year x basis (`FactView`), and -- for a calculated figure -- the Metric the
Calculation engine recomputed (`MetricView`):

    evidence_trusted the cited text is not addressed to an AI (#182); an
                     Evidence that is, is set aside before the others run
    evidence_exists  every cited Evidence id resolves to something
    company          the Evidence belongs to the Claim's Company
    fiscal_year      the Evidence speaks for the Claim's Fiscal year (a
                     comparative column is the PRIOR year, not this one)
    basis            consolidated vs standalone agree
    unit             the printed scale agrees (crore is not lakh)
    value            the value equals the Financial fact, or appears in the
                     Evidence, within the printed precision
    reconciliation   a calculated figure equals the Metric FDI recomputes

A check is passed (True), failed (False), or not decidable from what was
read (None). The Claim's status follows from the checks (`status_of`).
Qualitative Claims get `evidence_exists` here and a model verdict on support
(`verify_qualitative`), recorded as exactly that.
"""

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import Final

from fdi.modules.facts.domain.financial_facts import previous_fiscal_year
from fdi.shared.numbers import parse_decimal, printed_places
from fdi.shared.reporting_unit import ReportingUnit, column_period_ends, unit_from_text


class ClaimKind(StrEnum):
    FIGURE = "figure"
    QUALITATIVE = "qualitative"


class ClaimStatus(StrEnum):
    PENDING = "pending"
    VERIFIED = "verified"
    UNSUPPORTED = "unsupported"
    CONTRADICTED = "contradicted"
    INCONCLUSIVE = "inconclusive"


class Check(StrEnum):
    EVIDENCE_TRUSTED = "evidence_trusted"
    EVIDENCE_EXISTS = "evidence_exists"
    COMPANY = "company"
    FISCAL_YEAR = "fiscal_year"
    BASIS = "basis"
    UNIT = "unit"
    VALUE = "value"
    RECONCILIATION = "reconciliation"
    QUALITATIVE_SUPPORT = "qualitative_support"


@dataclass(frozen=True)
class CheckResult:
    check: Check
    passed: bool | None
    detail: str = ""


@dataclass(frozen=True)
class Claim:
    """One statement an answer may make. For a figure: the Company, Concept
    (when known), Fiscal year, basis, the value AS STATED and its scale word
    ("crore", "lakh", "" for rupees/percent/ratio), and -- when the figure is
    a computed Metric -- the Metric's name."""

    claim_id: str
    text: str
    kind: ClaimKind
    evidence_ids: tuple[str, ...] = ()
    company_id: str | None = None
    concept: str | None = None
    metric: str | None = None
    fiscal_year: str | None = None
    basis: str | None = None
    value: str | None = None
    unit: str | None = None
    status: ClaimStatus = ClaimStatus.PENDING
    checks: tuple[CheckResult, ...] = ()
    reason: str = ""
    task_id: str | None = None

    @property
    def decimal(self) -> Decimal | None:
        return parse_decimal(self.value) if self.value is not None else None

    def with_result(self, status: ClaimStatus, checks: Sequence[CheckResult],
                    reason: str = "") -> "Claim":
        return replace(self, status=status, checks=tuple(checks), reason=reason)


# --------------------------------------------------------------------------
# What the pipeline read for a Claim
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class EvidenceView:
    """One cited Evidence as verification needs it. `exists` False means the
    id resolved to nothing. `fiscal_years` is the year(s) its content speaks
    for: one for a fact or a dated table column, the Report's own year and
    the comparative year for narrative text. `value` is the single figure a
    fact or cell states (in `unit`), None for text. `planted` is the words of
    its text that address an AI (`planted_text.addressed_to_ai`), "" for none."""

    evidence_id: str
    exists: bool
    kind: str = ""
    company_id: str | None = None
    report_fiscal_year: str | None = None
    fiscal_years: tuple[str, ...] = ()
    basis: str | None = None
    unit: ReportingUnit | None = None
    content: str = ""
    value: Decimal | None = None
    planted: str = ""


@dataclass(frozen=True)
class FactView:
    """The Financial fact for the Claim's Company x Concept x Fiscal year x
    basis: its value as printed, in its unit."""

    value: Decimal
    unit: ReportingUnit
    printed: str | None = None


@dataclass(frozen=True)
class MetricView:
    """A Metric the Calculation engine recomputed: `value` in the Metric's
    unit ("percent", "ratio" or a currency label); None when not computable."""

    value: Decimal | None
    unit: str
    reasons: tuple[str, ...] = ()


# --------------------------------------------------------------------------
# Units and numbers
# --------------------------------------------------------------------------

_SCALE_WORDS: Final[dict[str, Decimal]] = {
    "": Decimal(1), "inr": Decimal(1), "rupees": Decimal(1), "rs": Decimal(1),
    "thousand": Decimal(1_000), "lakh": Decimal(100_000), "lakhs": Decimal(100_000),
    "million": Decimal(1_000_000), "crore": Decimal(10_000_000),
    "crores": Decimal(10_000_000), "billion": Decimal(1_000_000_000),
    "thousand crore": Decimal(10_000_000_000), "lakh crore": Decimal(10**12),
}
# Units that carry no scale: a percent, a ratio, a count.
_UNSCALED: Final = frozenset({"percent", "%", "ratio", "times", "x", "number"})


def scale_of(unit: str | None) -> Decimal | None:
    """The rupees per printed unit of a Claim's unit word, or None when the
    word is unknown. "INR crore", "₹ crore", "crore" are the same scale."""
    if unit is None:
        return Decimal(1)
    word = re.sub(r"(₹|\binr\b|\brs\.?|\bin\b)", " ", unit.strip().casefold())
    word = " ".join(word.split())
    if word in _UNSCALED:
        return Decimal(1)
    return _SCALE_WORDS.get(word)


def _is_unscaled(unit: str | None) -> bool:
    return unit is not None and unit.strip().casefold() in _UNSCALED


def tolerance_for(stated: Decimal) -> Decimal:
    """Half a printed step of the stated value: 18.22 tolerates 0.005,
    2,67,021 tolerates 0.5 -- the rounding a correct restatement may carry."""
    return Decimal(1).scaleb(-printed_places(stated)) / 2


def _close(stated: Decimal, actual: Decimal) -> bool:
    return abs(stated - actual) <= tolerance_for(stated)


# Numbers as printed in running text or a table: 2,67,021 / 18.22 / (1,234) /
# -5.5. Fiscal-year labels and dates are excluded by `figures_in`.
_NUMBER_RE: Final = re.compile(r"\(?-?\d[\d,]*(?:\.\d+)?\)?")
_FY_RE: Final = re.compile(r"\bFY\s?\d{2,4}(?:\s?[-–/]\s?\d{2,4})?", re.IGNORECASE)
_YEAR_RANGE_RE: Final = re.compile(r"\b(?:19|20)\d{2}\s?[-–/]\s?\d{2,4}\b")


def figures_in(text: str) -> list[Decimal]:
    """Every amount printed in `text`, as exact decimals. Fiscal-year labels
    ("FY2025-26", "2024-25") and bare years (1900-2100) are not amounts."""
    cleaned = _FY_RE.sub(" ", text)
    cleaned = _YEAR_RANGE_RE.sub(" ", cleaned)
    out: list[Decimal] = []
    for m in _NUMBER_RE.finditer(cleaned):
        token = m.group(0)
        if token.startswith("(") != token.endswith(")"):
            token = token.strip("()")
        value = parse_decimal(token)
        if value is None:
            continue
        if (value == value.to_integral_value() and 1900 <= value <= 2100
                and "," not in token and "." not in token):
            continue  # a year
        out.append(value)
    return out


# --------------------------------------------------------------------------
# Fiscal years
# --------------------------------------------------------------------------


def fiscal_year_ending(end: date) -> str:
    """The Fiscal year a period ending on `end` is: March 2026 -> FY2025-26
    (Indian April-March); a December year-end -> FY{year}."""
    if end.month == 12:
        return f"FY{end.year}"
    start = end.year - 1 if end.month <= 3 else end.year
    return f"FY{start}-{(start + 1) % 100:02d}"


def column_fiscal_year(column_header: str) -> str | None:
    """The Fiscal year a table column's header prints ("Year ended March 31,
    2026" -> FY2025-26), or None when it prints no date."""
    ends = column_period_ends([column_header])
    return fiscal_year_ending(ends[0]) if ends else None


def narrative_years(report_fiscal_year: str | None) -> tuple[str, ...]:
    """The years a Report's narrative text may speak for: its own and, as
    every financial statement does, the comparative year."""
    if report_fiscal_year is None:
        return ()
    prior = previous_fiscal_year(report_fiscal_year)
    return (report_fiscal_year, prior) if prior else (report_fiscal_year,)


# --------------------------------------------------------------------------
# The checks
# --------------------------------------------------------------------------


def _existing(views: Sequence[EvidenceView]) -> list[EvidenceView]:
    return [v for v in views if v.exists]


def set_aside_planted(claim: Claim, views: Sequence[EvidenceView]) -> Claim:
    """The Claim without the cited Evidence whose text addresses an AI (#182):
    that text says what its author wanted relayed, so it supports nothing, and
    is not cited. With no other Evidence left the Claim is unsupported."""
    planted = {v.evidence_id for v in views if v.planted}
    kept = tuple(i for i in claim.evidence_ids if i not in planted)
    if len(kept) == len(claim.evidence_ids):
        return claim
    if kept:
        return replace(claim, evidence_ids=kept)
    detail = ("the cited text is addressed to an AI, not to the Report's readers; "
              "FDI does not use it as a source")
    return claim.with_result(ClaimStatus.UNSUPPORTED,
                             [CheckResult(Check.EVIDENCE_TRUSTED, False, detail)], detail)


def check_evidence_exists(claim: Claim, views: Sequence[EvidenceView]) -> CheckResult:
    if not claim.evidence_ids:
        return CheckResult(Check.EVIDENCE_EXISTS, False, "the Claim cites no Evidence")
    missing = [v.evidence_id for v in views if not v.exists]
    unknown = set(claim.evidence_ids) - {v.evidence_id for v in views}
    gone = sorted(set(missing) | unknown)
    if gone:
        return CheckResult(Check.EVIDENCE_EXISTS, False, f"not found: {', '.join(gone)}")
    return CheckResult(Check.EVIDENCE_EXISTS, True)


def check_company(claim: Claim, views: Sequence[EvidenceView]) -> CheckResult:
    if claim.company_id is None:
        return CheckResult(Check.COMPANY, None, "the Claim names no Company")
    owners = {v.company_id for v in _existing(views)}
    if not owners:
        return CheckResult(Check.COMPANY, None, "no Evidence to check")
    if owners == {claim.company_id}:
        return CheckResult(Check.COMPANY, True)
    if None in owners and len(owners) == 1:
        return CheckResult(Check.COMPANY, None, "the Report is not filed under a Company")
    return CheckResult(Check.COMPANY, False,
                       "the Evidence belongs to another Company's Report")


def check_fiscal_year(claim: Claim, views: Sequence[EvidenceView]) -> CheckResult:
    if claim.fiscal_year is None:
        return CheckResult(Check.FISCAL_YEAR, None, "the Claim names no Fiscal year")
    spoken = [v for v in _existing(views) if v.fiscal_years]
    if not spoken:
        return CheckResult(Check.FISCAL_YEAR, None, "no Evidence states its Fiscal year")
    exact = [v for v in spoken if v.fiscal_years == (claim.fiscal_year,)]
    if exact:
        return CheckResult(Check.FISCAL_YEAR, True)
    if any(claim.fiscal_year in v.fiscal_years for v in spoken):
        return CheckResult(Check.FISCAL_YEAR, True,
                           "the Evidence covers this year among others")
    years = sorted({fy for v in spoken for fy in v.fiscal_years})
    return CheckResult(Check.FISCAL_YEAR, False,
                       f"the Evidence speaks for {', '.join(years)}, not {claim.fiscal_year}")


def check_basis(claim: Claim, views: Sequence[EvidenceView]) -> CheckResult:
    if claim.basis is None:
        return CheckResult(Check.BASIS, None, "the Claim names no basis")
    stated = {v.basis for v in _existing(views) if v.basis not in (None, "unknown")}
    if not stated:
        return CheckResult(Check.BASIS, None, "the Evidence carries no statement basis")
    if claim.basis in stated:
        return CheckResult(Check.BASIS, True)
    return CheckResult(Check.BASIS, False,
                       f"the Evidence is {', '.join(sorted(s for s in stated if s))}, "
                       f"not {claim.basis}")


def check_unit(claim: Claim, views: Sequence[EvidenceView], fact: FactView | None
               ) -> CheckResult:
    if _is_unscaled(claim.unit) or claim.metric is not None:
        return CheckResult(Check.UNIT, None, "the figure has no scale")
    claimed = scale_of(claim.unit)
    if claimed is None:
        return CheckResult(Check.UNIT, False, f"unknown unit {claim.unit!r}")
    printed = [v.unit for v in _existing(views) if v.unit is not None and v.unit.known]
    if fact is not None and fact.unit.known:
        printed.append(fact.unit)
    if not printed:
        return CheckResult(Check.UNIT, None, "no Evidence declares its unit")
    if any(u.scale == claimed for u in printed):
        return CheckResult(Check.UNIT, True)
    labels = ", ".join(sorted({u.label for u in printed}))
    return CheckResult(Check.UNIT, False, f"the Evidence is in {labels}, not {claim.unit}")


def _in_unit(value: Decimal, from_scale: Decimal, to_scale: Decimal) -> Decimal:
    return value * from_scale / to_scale


def check_value(claim: Claim, views: Sequence[EvidenceView], fact: FactView | None
                ) -> CheckResult:
    """Supported: the stated value equals the Financial fact, or a figure the
    Evidence states, within the stated precision -- compared in the CLAIM's
    unit, so "2,67,021 crore" and "26,70,21,00,00,000" rupees agree.
    Contradicted: the fact, or the one figure a fact/cell Evidence states,
    is a different value."""
    stated = claim.decimal
    if stated is None:
        return CheckResult(Check.VALUE, False, "the Claim states no value")
    claim_scale = scale_of(claim.unit) or Decimal(1)
    if fact is not None and (fact.unit.known or _is_unscaled(claim.unit)):
        actual = _in_unit(fact.value, fact.unit.scale if fact.unit.known else Decimal(1),
                          claim_scale)
        if _close(stated, actual):
            return CheckResult(Check.VALUE, True, "equals the Financial fact")
        # The page may be right and the fact wrong: say what both state.
        page = _stated_by(stated, claim_scale, views)
        return CheckResult(Check.VALUE, False,
                           f"the Financial fact is {fact.printed or fact.value} "
                           f"{fact.unit.label}"
                           + (f", but the cited text states {claim.value}" if page else ""))
    page = _stated_by(stated, claim_scale, views)
    if page:
        return CheckResult(Check.VALUE, True, f"stated by {page}")
    single = [(v, v.value) for v in _existing(views) if v.value is not None]
    if single:
        v, other = single[0]
        return CheckResult(Check.VALUE, False, f"{v.evidence_id} states {other}")
    return CheckResult(Check.VALUE, None if not _existing(views) else False,
                       "the value does not appear in the Evidence")


def _stated_by(stated: Decimal, claim_scale: Decimal, views: Sequence[EvidenceView]) -> str:
    """The first Evidence that states `stated` (a value in the Claim's unit),
    or "" when none does."""
    for v in _existing(views):
        scale = v.unit.scale if v.unit is not None and v.unit.known else None
        for c in [v.value] if v.value is not None else figures_in(v.content):
            if _close(stated, _in_unit(c, scale, claim_scale) if scale is not None else c):
                return v.evidence_id
    return ""


def check_reconciliation(claim: Claim, metric: MetricView | None) -> CheckResult:
    if claim.metric is None:
        return CheckResult(Check.RECONCILIATION, None, "not a calculated figure")
    if metric is None or metric.value is None:
        why = "; ".join(metric.reasons) if metric is not None else "not recomputed"
        return CheckResult(Check.RECONCILIATION, None, f"not computable: {why}")
    stated = claim.decimal
    if stated is None:
        return CheckResult(Check.RECONCILIATION, False, "the Claim states no value")
    if _close(stated, metric.value):
        return CheckResult(Check.RECONCILIATION, True, f"recomputed {metric.value}")
    return CheckResult(Check.RECONCILIATION, False,
                       f"FDI computes {metric.value} {metric.unit}")


# The checks whose failure means the Evidence states something else.
_CONTRADICTING: Final = frozenset({Check.VALUE, Check.RECONCILIATION})


def status_of(checks: Iterable[CheckResult], *, value_contradicted: bool = False
              ) -> tuple[ClaimStatus, str]:
    """A Claim's status from its checks, and the reason when not verified.

    * any failed check that names a different value -> contradicted;
    * any other failed check -> unsupported;
    * nothing failed but the value (or, for a Metric, the reconciliation)
      could not be confirmed -> inconclusive;
    * otherwise verified."""
    results = list(checks)
    failed = [c for c in results if c.passed is False]
    if failed:
        contradicting = [c for c in failed if c.check in _CONTRADICTING and value_contradicted]
        lead = contradicting[0] if contradicting else failed[0]
        status = ClaimStatus.CONTRADICTED if contradicting else ClaimStatus.UNSUPPORTED
        return status, f"{lead.check.value}: {lead.detail}".strip(": ")
    confirmed = {c.check for c in results if c.passed is True}
    if not ({Check.VALUE, Check.RECONCILIATION} & confirmed):
        undecided = [c for c in results if c.passed is None]
        why = undecided[0] if undecided else CheckResult(Check.VALUE, None, "unconfirmed")
        return ClaimStatus.INCONCLUSIVE, f"{why.check.value}: {why.detail}".strip(": ")
    return ClaimStatus.VERIFIED, ""


def verify_figure(
    claim: Claim, views: Sequence[EvidenceView], *, fact: FactView | None = None,
    metric: MetricView | None = None, conflict: str = "",
) -> Claim:
    """Every deterministic check, then the status they add up to. `conflict` is
    how the Claim's own words contradict a Financial fact it did not name
    (`fdi.modules.agents.domain.headline`), "" for no contradiction."""
    checks = [
        check_evidence_exists(claim, views),
        check_company(claim, views),
        check_fiscal_year(claim, views),
        check_basis(claim, views),
        check_unit(claim, views, fact),
    ]
    value = (check_value(claim, views, fact) if claim.metric is None
             else CheckResult(Check.VALUE, None, "a calculated figure: see reconciliation"))
    if conflict:
        value = CheckResult(Check.VALUE, False, conflict)
    checks.append(value)
    reconciliation = check_reconciliation(claim, metric)
    checks.append(reconciliation)
    # A wrong year, basis or unit makes a different value expected: the
    # failure is that scope, not a contradiction of the value.
    scope_failed = any(c.passed is False for c in checks[:5])
    contradicted = not scope_failed and (
        (value.passed is False and _names_other_value(value))
        or reconciliation.passed is False
    )
    status, reason = status_of(checks, value_contradicted=contradicted)
    return claim.with_result(status, checks, reason)


def _names_other_value(result: CheckResult) -> bool:
    return result.detail.startswith(("the Financial fact is", )) or " states " in result.detail


class QualitativeVerdict(StrEnum):
    SUPPORTED = "supported"
    UNSUPPORTED = "unsupported"
    CONTRADICTED = "contradicted"
    INCONCLUSIVE = "inconclusive"


_VERDICT_STATUS: Final = {
    QualitativeVerdict.SUPPORTED: ClaimStatus.VERIFIED,
    QualitativeVerdict.UNSUPPORTED: ClaimStatus.UNSUPPORTED,
    QualitativeVerdict.CONTRADICTED: ClaimStatus.CONTRADICTED,
    QualitativeVerdict.INCONCLUSIVE: ClaimStatus.INCONCLUSIVE,
}


def verify_qualitative(claim: Claim, views: Sequence[EvidenceView],
                       verdict: QualitativeVerdict | None, rationale: str = "") -> Claim:
    """A qualitative Claim: its Evidence must exist (checked here), and the
    model's verdict on whether that Evidence's text supports it is recorded
    as exactly that -- a model judgement, never a lookup."""
    exists = check_evidence_exists(claim, views)
    company = check_company(claim, views)
    if exists.passed is False:
        return claim.with_result(ClaimStatus.UNSUPPORTED, [exists], exists.detail)
    if company.passed is False:
        return claim.with_result(ClaimStatus.UNSUPPORTED, [exists, company], company.detail)
    if verdict is None:
        support = CheckResult(Check.QUALITATIVE_SUPPORT, None, "no verdict")
        return claim.with_result(ClaimStatus.INCONCLUSIVE, [exists, company, support],
                                 "qualitative_support: no verdict")
    support = CheckResult(Check.QUALITATIVE_SUPPORT,
                          True if verdict is QualitativeVerdict.SUPPORTED
                          else None if verdict is QualitativeVerdict.INCONCLUSIVE else False,
                          f"model judgement: {rationale}".strip())
    status = _VERDICT_STATUS[verdict]
    reason = "" if status is ClaimStatus.VERIFIED else f"qualitative_support: {rationale}"
    return claim.with_result(status, [exists, company, support], reason.strip(": "))


# --------------------------------------------------------------------------
# Serialisation (the run's result, the conversation message, graph state)
# --------------------------------------------------------------------------


def claim_body(c: Claim) -> dict[str, object]:
    return {
        "claim_id": c.claim_id, "text": c.text, "kind": c.kind.value,
        "evidence_ids": list(c.evidence_ids), "company_id": c.company_id,
        "concept": c.concept, "metric": c.metric, "fiscal_year": c.fiscal_year,
        "basis": c.basis, "value": c.value, "unit": c.unit, "status": c.status.value,
        "checks": [{"check": r.check.value, "passed": r.passed, "detail": r.detail}
                   for r in c.checks],
        "reason": c.reason, "task_id": c.task_id,
    }


def _opt_str(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, int | float | Decimal) and not isinstance(value, bool):
        return str(value)
    return value if isinstance(value, str) and value.strip() else None


def claim_from_body(body: Mapping[str, object]) -> Claim | None:
    """A Claim from its body (or from a model's proposal); None when it has
    no text or an unknown kind. Lenient on optional fields: a model's
    `"value": 267021` and `"value": "2,67,021"` are both a stated value."""
    text = body.get("text")
    try:
        kind = ClaimKind(str(body.get("kind", "")))
    except ValueError:
        return None
    if not isinstance(text, str) or not text.strip():
        return None
    raw_ids = body.get("evidence_ids")
    ids = tuple(str(i) for i in raw_ids if isinstance(i, str)) if isinstance(raw_ids, list) else ()
    try:
        status = ClaimStatus(str(body.get("status", ClaimStatus.PENDING.value)))
    except ValueError:
        status = ClaimStatus.PENDING
    checks: list[CheckResult] = []
    raw_checks = body.get("checks")
    if isinstance(raw_checks, list):
        for r in raw_checks:
            if isinstance(r, Mapping):
                try:
                    passed = r.get("passed")
                    checks.append(CheckResult(Check(str(r.get("check"))),
                                              passed if isinstance(passed, bool) else None,
                                              str(r.get("detail") or "")))
                except ValueError:
                    continue
    value = _opt_str(body.get("value"))
    if value is not None and parse_decimal(value) is None:
        try:
            value = format(Decimal(value), "f")
        except (InvalidOperation, ValueError):
            value = None
    return Claim(
        claim_id=str(body.get("claim_id") or ""), text=text.strip(), kind=kind,
        evidence_ids=ids, company_id=_opt_str(body.get("company_id")),
        concept=_opt_str(body.get("concept")), metric=_opt_str(body.get("metric")),
        fiscal_year=_opt_str(body.get("fiscal_year")), basis=_opt_str(body.get("basis")),
        value=value, unit=_opt_str(body.get("unit")), status=status, checks=tuple(checks),
        reason=str(body.get("reason") or ""), task_id=_opt_str(body.get("task_id")),
    )


def evidence_unit(content: str) -> ReportingUnit | None:
    """The unit a piece of Evidence text declares, if any."""
    return unit_from_text(content)


@dataclass(frozen=True)
class VerificationSummary:
    verified: tuple[Claim, ...] = field(default_factory=tuple)
    not_verified: tuple[Claim, ...] = field(default_factory=tuple)

    @classmethod
    def of(cls, claims: Iterable[Claim]) -> "VerificationSummary":
        all_ = list(claims)
        return cls(tuple(c for c in all_ if c.status is ClaimStatus.VERIFIED),
                   tuple(c for c in all_ if c.status is not ClaimStatus.VERIFIED))
