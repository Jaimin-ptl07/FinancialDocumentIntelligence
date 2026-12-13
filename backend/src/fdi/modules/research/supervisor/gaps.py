"""The gaps research ran into, as the answer states them (#140).

When nothing verified, the answer says what the fact tools reported absent --
a Company x Concept x Fiscal year x basis and why -- and which Fiscal years and
bases FDI holds for that Company, instead of only "could not verify". The gaps
are read from the run's recorded tool calls (state never holds tool results),
named from the scope's Companies and the taxonomy's Concepts, and rendered by
the answer policy (`fdi.modules.agents.domain.answer_policy`).

When no tool reported a gap, the scope still says why (F-AN-4): the Fiscal
years and basis the question asked for that the Company's Reports do not
cover (`scope_gaps`)."""

from collections.abc import Iterable, Mapping
from typing import Any, Protocol

from fdi.modules.agents import ReportedGap, reported_gaps
from fdi.modules.agents.domain.answer_policy import AnswerGap, Holding, Missing
from fdi.modules.research.supervisor.scope import single_company
from fdi.modules.research.supervisor.state import SupervisorState, as_list, as_map


class RecordedCall(Protocol):
    """What `run_gaps` reads of one recorded tool call (an
    `agent_tool_invocation` row, as `RunContext.invocations` returns it)."""

    @property
    def step(self) -> int: ...
    @property
    def ordinal(self) -> int: ...
    @property
    def tool(self) -> str: ...
    @property
    def status(self) -> str: ...
    @property
    def arguments(self) -> Any: ...
    @property
    def result(self) -> Any: ...


def run_gaps(invocations: Iterable[RecordedCall],
             state: SupervisorState) -> list[ReportedGap]:
    """Every gap the run's completed fact-tool calls reported, in call order,
    each once, with its Company filled in from the scope when the call named
    none."""
    default = single_company(state)
    seen: set[tuple[str | None, str, str, str]] = set()
    out: list[ReportedGap] = []
    for row in sorted(invocations, key=lambda r: (r.step, r.ordinal)):
        if row.status != "completed" or not isinstance(row.result, Mapping):
            continue
        for g in reported_gaps(row.tool, row.arguments or {}, row.result):
            company = g.company_id or default
            key = (company, g.concept, g.fiscal_year, g.basis)
            if key in seen:
                continue
            seen.add(key)
            out.append(ReportedGap(company_id=company, concept=g.concept,
                                   fiscal_year=g.fiscal_year, basis=g.basis,
                                   reason=g.reason))
    return out


def answer_gaps(gaps: Iterable[ReportedGap], state: SupervisorState,
                concept_names: Mapping[str, str]) -> tuple[list[AnswerGap], list[Holding]]:
    """The gaps named as the Invitee reads them, and -- for each Company they
    are about -- the Fiscal years and bases its Reports in scope cover. A gap
    about a Company outside the scope is not stated: FDI could not name it."""
    scope = state.get("scope") or {}
    names = {str(as_map(c).get("company_id")): str(as_map(c).get("name"))
             for c in as_list(scope.get("companies"))
             if as_map(c).get("company_id") and as_map(c).get("name")}
    stated: list[AnswerGap] = []
    companies: list[str] = []
    for g in gaps:
        if g.company_id is None or g.company_id not in names:
            continue
        stated.append(AnswerGap(company=names[g.company_id],
                                concept=concept_names.get(g.concept) or g.concept,
                                fiscal_year=g.fiscal_year, basis=g.basis, reason=g.reason))
        if g.company_id not in companies:
            companies.append(g.company_id)
    holdings = [Holding(company=names[c], fiscal_years=_held(scope, c)) for c in companies]
    return stated, holdings


def scope_gaps(state: SupervisorState) -> tuple[list[Missing], list[Holding]]:
    """For each named Company in scope: the asked Fiscal years its Reports do
    not cover, or cover without the asked basis, and what FDI holds for it. A
    Report whose bases are unknown is not said to lack one."""
    scope = state.get("scope") or {}
    basis = scope.get("basis")
    asked = [fy for fy in as_list(scope.get("fiscal_years")) if isinstance(fy, str)]
    missing: list[Missing] = []
    holdings: list[Holding] = []
    for c in as_list(scope.get("companies")):
        company_id, name = as_map(c).get("company_id"), as_map(c).get("name")
        if not (isinstance(company_id, str) and isinstance(name, str) and name):
            continue
        held = _held(scope, company_id)
        bases = dict(held)
        for fy in asked:
            if fy not in bases:
                missing.append(Missing(name, fy))
            elif isinstance(basis, str) and basis and bases[fy] and basis not in bases[fy]:
                missing.append(Missing(name, fy, basis))
        holdings.append(Holding(company=name, fiscal_years=held))
    return missing, holdings


def _held(scope: Mapping[str, object], company_id: str
          ) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """company_id's Fiscal years in the scope's Reports, oldest first, each
    with the bases its statements cover."""
    years: dict[str, set[str]] = {}
    for r in as_list(scope.get("reports")):
        report = as_map(r)
        fy = report.get("fiscal_year")
        if report.get("company_id") != company_id or not isinstance(fy, str) or not fy:
            continue
        years.setdefault(fy, set()).update(
            b for b in as_list(report.get("bases")) if isinstance(b, str))
    return tuple((fy, tuple(sorted(years[fy]))) for fy in sorted(years))
