"""Evidence-first answers (S7, ADR-0012). Pure.

Only verified Claims reach an answer. The model that writes the answer is
given the verified Claims and their Evidence and nothing else; this module
then CHECKS what it wrote: every figure in the answer text must be the value
of a verified Claim (at the precision the text prints it). An answer that
states any other figure is discarded and replaced with a deterministic
rendering of the verified Claims -- a fluent but unverified number never
reaches the Invitee. Unverified Claims are listed separately, labelled, with
the reason they did not verify.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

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


def render_answer(verified: Sequence[Claim], *, lead: str = "") -> str:
    """The deterministic answer: the verified Claims, one per line, each with
    its citation markers. Used when the model's answer broke the policy, or
    when no model may write one."""
    if not verified:
        return (lead + "\n\n" if lead else "") + (
            "FDI could not verify an answer to this question from the Reports.")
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
