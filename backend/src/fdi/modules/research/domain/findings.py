"""Research sessions' pure rules (S8, design §5.4 / §7.3F, ADR-0013).

A **Finding** is what one Agent task of an investigation concluded: a title,
a description, the Claims it rests on (each with its Evidence ids and its
verification status), the Concepts and Fiscal years it is about, and a
status derived from its Claims -- never asserted by a model. Findings are
assembled here from a finished run's tasks and Claims; persisting them (and
the Evidence snapshots that keep them checkable) is `fdi.modules.research.services.sessions`.

Every write an agent causes is keyed, so a resumed run never duplicates it
(design §13.3): a Finding by (run, task), an Analytics result by (run, Metric,
Company, Fiscal year, basis), a comparison result by (run, tool call). The
keys are built here so every caller builds the same one.
"""

import hashlib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Final

from fdi.modules.agents.domain.claims import Claim, ClaimKind, ClaimStatus, claim_body

MAX_TITLE: Final = 200
MAX_DESCRIPTION: Final = 2_000
# What a follow-up run in a Research session is given: the most recent
# verified Claims of its Findings, each once.
MAX_SESSION_CLAIMS: Final = 60


class FindingStatus(StrEnum):
    VERIFIED = "verified"                      # every Claim verified
    PARTIALLY_VERIFIED = "partially_verified"  # some verified, some not
    NOT_VERIFIED = "not_verified"              # none verified


class FindingType(StrEnum):
    FIGURES = "figures"          # what the Reports state (Research, figures only)
    EXPLANATION = "explanation"  # why, from the Reports' own text (Research)
    ANALYSIS = "analysis"        # Metrics FDI computed (Analytics)
    COMPARISON = "comparison"    # across Fiscal years or Companies (Comparison)
    EXTRACTION = "extraction"    # Extracted values (Extraction)


_TYPE_OF_SPECIALIST: Final = {
    "analytics": FindingType.ANALYSIS,
    "comparison": FindingType.COMPARISON,
    "extraction": FindingType.EXTRACTION,
}


@dataclass(frozen=True)
class TaskOutput:
    """What one finished Agent task handed back: its plan key, specialist,
    description and summary. Its Claims carry the key as `task_id`."""

    key: str
    specialist: str
    description: str
    summary: str = ""


@dataclass(frozen=True)
class Finding:
    key: str
    title: str
    description: str
    type: FindingType
    status: FindingStatus
    claims: tuple[Mapping[str, object], ...]
    concepts: tuple[str, ...] = ()
    fiscal_years: tuple[str, ...] = ()
    evidence_ids: tuple[str, ...] = field(default_factory=tuple)


def finding_status(claims: Sequence[Claim]) -> FindingStatus:
    verified = sum(1 for c in claims if c.status is ClaimStatus.VERIFIED)
    if verified and verified == len(claims):
        return FindingStatus.VERIFIED
    return FindingStatus.PARTIALLY_VERIFIED if verified else FindingStatus.NOT_VERIFIED


def finding_type(specialist: str, claims: Sequence[Claim]) -> FindingType:
    known = _TYPE_OF_SPECIALIST.get(specialist)
    if known is not None:
        return known
    if any(c.kind is ClaimKind.QUALITATIVE for c in claims):
        return FindingType.EXPLANATION
    return FindingType.FIGURES


def _title(text: str) -> str:
    cleaned = " ".join(text.split())
    if len(cleaned) <= MAX_TITLE:
        return cleaned
    return cleaned[: MAX_TITLE - 3].rstrip() + "..."


def _unique(values: Iterable[str | None]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(v for v in values if v))


def finding_of(key: str, title: str, description: str, specialist: str,
               claims: Sequence[Claim]) -> Finding:
    return Finding(
        key=key, title=_title(title) or "Finding",
        description=" ".join(description.split())[:MAX_DESCRIPTION],
        type=finding_type(specialist, claims), status=finding_status(claims),
        claims=tuple(claim_body(c) for c in claims),
        concepts=_unique(c.concept or c.metric for c in claims),
        fiscal_years=tuple(sorted(_unique(c.fiscal_year for c in claims))),
        evidence_ids=_unique(i for c in claims for i in c.evidence_ids),
    )


def assemble_findings(run_id: str, tasks: Sequence[TaskOutput],
                      claims: Sequence[Claim]) -> list[Finding]:
    """One Finding per task that produced Claims, in plan order, keyed by
    (run, task) so saving it twice is saving it once. A task with no Claims
    concluded nothing checkable and leaves no Finding."""
    by_task: dict[str, list[Claim]] = {}
    for c in claims:
        by_task.setdefault(c.task_id or "", []).append(c)
    out: list[Finding] = []
    for t in tasks:
        mine = by_task.pop(t.key, [])
        if mine:
            out.append(finding_of(finding_key(run_id, t.key), t.description,
                                  t.summary or t.description, t.specialist, mine))
    # Claims no planned task owns (a resumed state from before S8): one Finding.
    rest = [c for cs in by_task.values() for c in cs]
    if rest:
        out.append(finding_of(finding_key(run_id, "_"), "Other findings", "",
                              "research", rest))
    return out


def finding_key(run_id: str, task_key: str) -> str:
    return f"run:{run_id}:{task_key}"


def message_finding_key(message_id: str) -> str:
    """A Finding imported from an answered Conversation message."""
    return f"message:{message_id}"


def result_key(*parts: object) -> str:
    """A stable idempotency key for a saved result from its identifying parts."""
    raw = "\x1f".join("" if p is None else str(p) for p in parts)
    return hashlib.sha256(raw.encode()).hexdigest()[:40]


def session_memory(findings: Sequence[Mapping[str, object]], *,
                   max_claims: int = MAX_SESSION_CLAIMS) -> list[dict[str, object]]:
    """The verified Claims a follow-up run in a Research session starts from
    (findings oldest first): newest first wins the budget, each Claim once,
    in the shape Conversation memory uses (`fdi.modules.agents.domain.plan`)."""
    seen: set[tuple[object, ...]] = set()
    out: list[dict[str, object]] = []
    for f in reversed(findings):
        raw = f.get("claims")
        for c in reversed(raw if isinstance(raw, list) else []):
            if not isinstance(c, Mapping) or c.get("status") != ClaimStatus.VERIFIED.value:
                continue
            key = (c.get("text"), c.get("value"), c.get("fiscal_year"), c.get("basis"))
            if key in seen:
                continue
            seen.add(key)
            out.append({k: c.get(k) for k in (
                "text", "kind", "company_id", "concept", "metric", "fiscal_year", "basis",
                "value", "unit", "evidence_ids")})
            if len(out) >= max_claims:
                return list(reversed(out))
    return list(reversed(out))
