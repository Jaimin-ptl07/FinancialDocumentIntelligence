"""The run's Company scope as the nodes read it: the single Company, the Reports'
Companies, whether a tool call reaches outside a pinned scope (UX3, ADR-0019),
completing a proposed Claim from the scope, and the scope line the prompts show. Split
out of the graph module (`graph.py`)."""

from collections.abc import Mapping
from dataclasses import replace
from typing import Any, Final

from fdi.modules.agents.domain.claims import (
    Claim,
    ClaimStatus,
)
from fdi.modules.documents import DocumentRepository
from fdi.modules.research.supervisor.state import (
    SupervisorState,
    as_list,
    as_map,
)


def no_reports(name: str, near: list[str]) -> str:
    """The answer to a Company name nothing matches: "Did you mean ...?" when
    it nearly spells one (#136) -- never a guess at which -- else that FDI
    holds no Reports for it."""
    text = f"FDI holds no Reports for a company called \"{name}\"."
    if len(near) == 1:
        return f"{text} Did you mean {near[0]}?"
    if near:
        return f"{text} Did you mean one of: {', '.join(near[:5])}?"
    return text


def single_company(state: SupervisorState) -> str | None:
    """The run's Company when its scope holds exactly one (a tool's default)."""
    scope = state.get("scope") or {}
    ids = [c for c in as_list(scope.get("company_ids")) if isinstance(c, str)]
    company = scope.get("company_id")
    if len(ids) > 1:
        return None
    return company if isinstance(company, str) else None


def _report_companies(state: SupervisorState) -> dict[str, str]:
    """doc_id -> company_id over the scope's Reports."""
    return {str(r["doc_id"]): str(r["company_id"])
            for r in as_list((state.get("scope") or {}).get("reports"))
            if isinstance(r, Mapping) and r.get("doc_id") and r.get("company_id")}


def _evidence_company(claim: Claim, state: SupervisorState) -> str | None:
    """The one scope Company every cited Evidence's Report belongs to."""
    by_doc = _report_companies(state)
    found = {by_doc.get(e.split(":", 1)[0]) for e in claim.evidence_ids}
    return found.pop() if len(found) == 1 else None


# The tool arguments that name a Company, a Report or an Evidence (which
# names its Report), anywhere in a call's arguments.
_COMPANY_KEYS: Final = frozenset({"company_id", "company_ids"})


_DOC_KEYS: Final = frozenset({"doc_id", "doc_ids", "report_ids"})


_EVIDENCE_KEYS: Final = frozenset({"evidence_id", "evidence_ids"})


def _named(arguments: object, keys: frozenset[str]) -> list[str]:
    out: list[str] = []
    if isinstance(arguments, Mapping):
        for k, v in arguments.items():
            if k in keys:
                out += [x for x in (v if isinstance(v, list | tuple) else [v])
                        if isinstance(x, str)]
            else:
                out += _named(v, keys)
    elif isinstance(arguments, list | tuple):
        for v in arguments:
            out += _named(v, keys)
    return out


async def outside_scope(s: Any, state: SupervisorState,
                        arguments: Mapping[str, object]) -> str | None:
    """Why a call reaches outside the Conversation's pinned Companies (UX3,
    ADR-0019), or None when it does not (or nothing is pinned)."""
    scope = state.get("scope") or {}
    if not scope.get("restricted"):
        return None
    allowed = {c for c in as_list(scope.get("pinned_ids")) if isinstance(c, str)}
    names = ", ".join(str(as_map(c).get("name")) for c in as_list(scope.get("companies")))
    refusal = (f"outside this conversation's scope ({names}); use only its Companies' "
               "Reports")
    if any(c not in allowed for c in _named(arguments, _COMPANY_KEYS)):
        return refusal
    by_doc = _report_companies(state)
    docs = set(_named(arguments, _DOC_KEYS))
    docs |= {e.split(":", 1)[0] for e in _named(arguments, _EVIDENCE_KEYS) if ":" in e}
    for doc_id in docs - set(by_doc):
        document = await DocumentRepository(s).get(doc_id)
        if document is None or document.company_id not in allowed:
            return refusal
    return None


def scoped(claim: Claim, state: SupervisorState, claim_id: str, task_key: str) -> Claim:
    """A proposed Claim completed from the run's scope: its Company (the
    scope's one Company, or the one its Evidence's Reports belong to), and the
    basis when the scope fixed one and the Claim named none."""
    scope = state.get("scope") or {}
    basis = scope.get("basis")
    return replace(
        claim, claim_id=claim_id, task_id=task_key, status=ClaimStatus.PENDING, checks=(),
        company_id=claim.company_id or single_company(state)
        or _evidence_company(claim, state),
        basis=claim.basis or (basis if isinstance(basis, str) else None),
    )


def scope_line(state: SupervisorState) -> str:
    scope = state.get("scope") or {}
    name = scope.get("company_name")
    names = [str(as_map(c).get("name")) for c in as_list(scope.get("companies"))
             if as_map(c).get("name")]
    years = scope.get("fiscal_years") or []
    reports = scope.get("reports") or []
    basis = scope.get("basis")
    if not name and not names:
        return "Scope: all Reports FDI holds."
    covered = as_list(years) or sorted({str(r.get("fiscal_year")) for r in as_list(reports)
                                      if isinstance(r, Mapping) and r.get("fiscal_year")},
                                     reverse=True)
    parts = [f"Companies: {', '.join(names)}" if len(names) > 1 else f"Company: {name}"]
    if covered:
        parts.append(f"Fiscal years: {', '.join(str(y) for y in covered)}")
    parts.append(f"Basis: {basis}" if basis else "Basis: as each figure states")
    if scope.get("period_note"):
        # How a relative period ("last financial year") was read (F-AN-7).
        parts.append(f"Period: {scope['period_note']}")
    return "Scope -- " + "; ".join(parts) + "."


def clarification_settled(*, companies: int, named: bool, carried: bool) -> bool:
    """Whether the scope already answers a clarification the model asked for
    (F-AN-8): a Company the turn named resolved, or the previous turn's carried
    over, or exactly one pinned. A year or basis left open is not a reason to
    ask -- the scope reads the latest Report and the answer states what it
    used. No Company, or several pinned and none named, still asks."""
    return companies > 0 and (named or carried or companies == 1)
