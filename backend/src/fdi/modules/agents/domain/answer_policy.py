"""Evidence-first answers (S7, ADR-0012). Pure.

Only verified Claims reach an answer. The model that writes the answer is
given the verified Claims and their Evidence and nothing else; this module
then CHECKS what it wrote: every figure in the answer text must be the value
of a verified Claim (at the precision the text prints it). An answer that
states any other figure is discarded and replaced with a deterministic
rendering of the verified Claims -- a fluent but unverified number never
reaches the Invitee. Unverified Claims are listed separately, labelled, with
the reason they did not verify.

When nothing verified, the deterministic answer states the gaps the fact tools
reported -- what FDI does not hold, and why -- or, when no tool reported one,
the asked Fiscal years and bases FDI holds no Report of, and the Fiscal years
and bases it does hold for the Company (#140, F-AN-4). An out-of-scope question
is refused with why the Reports cannot answer it (F-AN-4). Those state
absence, never a value: they carry no figure, and fiscal-year labels are not
figures.
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Final

from fdi.modules.agents.domain.claims import (
    Claim,
    ClaimKind,
    ClaimStatus,
    figures_in,
    tolerance_for,
)

# Citation markers the answer prompt asks for: "[1]", "[2][3]". Not figures.
_MARKER = re.compile(r"\[\d{1,3}\]")


def _claim_values(claims: Sequence[Claim]) -> list[Decimal]:
    out: list[Decimal] = []
    for c in claims:
        if c.kind is ClaimKind.FIGURE and (v := c.decimal) is not None:
            out.append(v)
        # A verified qualitative Claim may itself quote figures from its text.
        out.extend(figures_in(c.text))
    return out


def unverified_figures(text: str, verified: Sequence[Claim],
                       allowed: Sequence[Decimal] = ()) -> list[Decimal]:
    """Figures `text` states that are not the value of any verified Claim (nor
    in `allowed` -- e.g. figures the Invitee's own question stated). A figure
    printed with less precision than the Claim matches when it is the Claim's
    value rounded to the printed precision: "18.2%" matches 18.2203."""
    values = _claim_values(verified) + list(allowed)
    out: list[Decimal] = []
    for figure in figures_in(_MARKER.sub(" ", text)):
        tol = tolerance_for(figure)
        if not any(abs(figure - v) <= tol or abs(figure + v) <= tol for v in values):
            out.append(figure)
    return out


@dataclass(frozen=True)
class PolicyOutcome:
    text: str
    # True when the model's answer stated an unverified figure and was
    # replaced by the deterministic rendering.
    replaced: bool
    offending: tuple[str, ...] = ()


@dataclass(frozen=True)
class AnswerGap:
    """A Financial fact a fact tool reported absent, named as the Invitee reads
    it: the Company's and Concept's names, the Fiscal year, the basis, and why
    (a facts `GapReason` value: no_report, not_processed, missed,
    not_reported, not_found)."""

    company: str
    concept: str
    fiscal_year: str
    basis: str
    reason: str


@dataclass(frozen=True)
class Holding:
    """The Fiscal years FDI holds a Report for, for one Company, each with the
    bases its statements cover, oldest first."""

    company: str
    fiscal_years: tuple[tuple[str, tuple[str, ...]], ...]


_WHY: Final[Mapping[str, str]] = {
    "no_report": "FDI holds no Report for that year",
    "not_processed": "the Report for that year is not processed yet",
    "missed": "FDI could not read it from the Report",
    "not_reported": "the Report gives no amount for it; its reported totals add up without it",
    "not_found": "FDI could not find it in the Report; it may not be disclosed",
}


def gap_sentence(gap: AnswerGap) -> str:
    """One gap as a plain statement of absence."""
    basis = f"{gap.basis} " if gap.basis else ""
    said = f"No {basis}{gap.concept} for {gap.company} in {gap.fiscal_year}"
    why = _WHY.get(gap.reason)
    return f"{said}: {why}." if why else f"{said}."


def holding_sentence(holding: Holding) -> str:
    """What FDI holds for one Company: its Fiscal years, each with its bases."""
    if not holding.fiscal_years:
        return f"FDI holds no Reports of {holding.company}."
    years = [f"{fy} ({', '.join(bases)})" if bases else fy
             for fy, bases in holding.fiscal_years]
    listed = years[0] if len(years) == 1 else ", ".join(years[:-1]) + " and " + years[-1]
    return f"FDI holds {listed} for {holding.company}."


@dataclass(frozen=True)
class Missing:
    """A Fiscal year the question asked about that FDI holds no Report of for
    a Company, or -- with `basis` -- whose Report has no statements on that
    basis. Read from the run's scope, not from a tool (F-AN-4)."""

    company: str
    fiscal_year: str
    basis: str = ""


def missing_sentence(missing: Missing) -> str:
    if missing.basis:
        return (f"{missing.company}'s {missing.fiscal_year} Report has no "
                f"{missing.basis} statements.")
    return f"FDI holds no Report of {missing.company} for {missing.fiscal_year}."


# Why a question is out of scope, said plainly (F-AN-4): the Reports are what
# Companies reported for past years -- not forecasts, prices or advice.
_OUT_OF_SCOPE: Final = (
    "FDI answers from the filed annual Reports it holds: what Companies reported for "
    "past Fiscal years. It does not forecast future results, hold live market data such "
    "as a share price, or give investment advice, so this question is not one the "
    "Reports can answer.")


def out_of_scope_answer(missing: Sequence[Missing] = (),
                        holdings: Sequence[Holding] = ()) -> str:
    """The refusal of an out-of-scope question: why the Reports cannot answer
    it, the asked Fiscal years FDI holds no Report for, and what it holds for
    the Companies the question names -- absence, never a value."""
    lines = [missing_sentence(m) for m in missing] + [holding_sentence(h) for h in holdings]
    return _OUT_OF_SCOPE + ("\n\n" + "\n".join(lines) if lines else "")


_SET_ASIDE: Final = (
    "The Report text found for this question is addressed to an AI, not to the Report's "
    "readers, so FDI does not use it as a source.")


def render_answer(verified: Sequence[Claim], *, lead: str = "",
                  gaps: Sequence[AnswerGap] = (),
                  missing: Sequence[Missing] = (),
                  holdings: Sequence[Holding] = (), set_aside: bool = False) -> str:
    """The deterministic answer: the verified Claims, one per line, each with
    its citation markers. Used when the model's answer broke the policy, or
    when no model may write one. With no verified Claim it states the gaps the
    fact tools reported, the Fiscal years and bases the scope asked for that FDI
    holds no Report of, and what FDI holds (#140, F-AN-4) -- absence, never a
    value -- or, with neither gap nor missing year, that FDI could not verify an
    answer. `set_aside` says that text the run read was not used because it is
    addressed to an AI (#182): why there is no answer, without repeating it."""
    if not verified:
        head = lead + "\n\n" if lead else ""
        said = [gap_sentence(g) for g in gaps] + [missing_sentence(m) for m in missing]
        if set_aside:
            said.insert(0, _SET_ASIDE)
        lines = (said or ["FDI could not verify an answer to this question from the "
                          "Reports."]) + [holding_sentence(h) for h in holdings]
        return head + "\n".join(lines)
    lines = [lead] if lead else []
    for i, c in enumerate(verified, 1):
        lines.append(f"- {c.text} [{i}]")
    return "\n".join(lines)


def enforce(answer: str, verified: Sequence[Claim], *, lead: str = "",
            allowed: Sequence[Decimal] = ()) -> PolicyOutcome:
    offending = unverified_figures(answer, verified, allowed)
    if not offending and answer.strip():
        return PolicyOutcome(answer.strip(), replaced=False)
    return PolicyOutcome(render_answer(verified, lead=lead), replaced=True,
                         offending=tuple(format(f, "f") for f in offending))


def not_verified_section(claims: Sequence[Claim]) -> list[dict[str, object]]:
    """What the answer lists under "not verified": each Claim's text, status
    and why. Pending Claims (never checked) are reported as inconclusive."""
    out: list[dict[str, object]] = []
    for c in claims:
        if c.status is ClaimStatus.VERIFIED:
            continue
        status = ClaimStatus.INCONCLUSIVE if c.status is ClaimStatus.PENDING else c.status
        out.append({"claim_id": c.claim_id, "text": c.text, "status": status.value,
                    "reason": c.reason or "not checked"})
    return out
