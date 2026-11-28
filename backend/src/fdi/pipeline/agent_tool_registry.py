"""The agents' tool registry (S7, design §4.2 / §13.2, ADR-0011).

One registry, one shape per tool: a name, the description the model reads,
Pydantic-validated arguments, a write class, the specialists allowed to call
it, and an executor whose result maps to Evidence. Every agent tool call goes
through `ToolRegistry.call`, which refuses -- with a structured error the
model can read, never an exception -- a tool the calling specialist may not
use, any tool that writes (agents may call no write tool in S7 at all), and
arguments that do not validate.

The research tools are thin views over FDI's services and contain no
retrieval logic of their own:

    resolve_company               S2 CompanyRegistry.resolve_company
    search_company_documents      S4 retrieve (hybrid, Company/years scope)
    search_document_sections      S4 retrieve (hybrid, one Report, passages)
    search_financial_tables       S4 retrieve (hybrid, tables and cells)
    get_document_page             S4 inspect (page)
    get_table_details             S4 inspect (table / cell)
    get_note_references           S4 retrieve (structural: references / note)
    inspect_evidence              S4 inspect (any Evidence id)
    get_financial_fact            S5 FinancialFactService.fact
    calculate_metric              S5 FinancialFactService.calculate
    compare_concept_across_reports S5 FinancialFactService.history

Report text in a result is DATA: the agent's prompt says so, and the runtime
wraps every tool result in a labelled data block before the model sees it.
"""

from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Annotated, Final, Literal

import structlog
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.core.agent_runtime import WriteClass
from fdi.core.evidence import Evidence, EvidenceKind, RetrievalPath, evidence_body, fact_ref
from fdi.core.fact_projection import line_item_evidence_id
from fdi.core.financial_facts import Column, FinancialFact
from fdi.pipeline.companies import CompanyRegistry
from fdi.pipeline.embeddings import EmbeddingClient
from fdi.pipeline.financial_facts import FinancialFactsError, FinancialFactService
from fdi.pipeline.retrieval_service import (
    RetrievalRequest,
    RetrievalService,
    Scope,
    StructuralTarget,
)
from fdi.pipeline.vectorstore import VectorStore
from fdi.platform.storage.artifact_store import ArtifactStore

log = structlog.get_logger(__name__)

RESEARCH: Final = "research"
VERIFICATION: Final = "verification"

# What the model sees of one Evidence's content: enough to read a passage or
# a table, bounded so one search cannot flood the conversation.
EVIDENCE_CONTENT_CHARS: Final = 1_500
MAX_K: Final = 20

_Id = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
_FY = Annotated[str, StringConstraints(pattern=r"^FY\d{4}(-\d{2})?$")]
_Tag = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.-]{1,64}$")]
_Query = Annotated[str, StringConstraints(min_length=2, max_length=500)]
_EvidenceId = Annotated[str, StringConstraints(min_length=3, max_length=512)]
_Basis = Literal["consolidated", "standalone"]


@dataclass(frozen=True)
class ToolEnv:
    """What a tool may use: the run's own session and FDI's services."""

    session: AsyncSession
    store: ArtifactStore
    embedder: EmbeddingClient | None = None
    vector_store: VectorStore | None = None
    company_id: str | None = None

    def retrieval(self) -> RetrievalService:
        return RetrievalService(session=self.session, store=self.store, embedder=self.embedder,
                                vector_store=self.vector_store)

    def facts(self) -> FinancialFactService:
        return FinancialFactService(session=self.session, store=self.store)


@dataclass(frozen=True)
class ToolResult:
    data: dict[str, object]
    evidence_ids: tuple[str, ...] = ()


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


Executor = Callable[[BaseModel, ToolEnv], Awaitable[ToolResult]]


@dataclass(frozen=True)
class RegisteredTool:
    name: str
    description: str
    args: type[BaseModel]
    write_class: WriteClass
    allowed: frozenset[str]
    run: Executor

    @property
    def schema(self) -> dict[str, object]:
        params = self.args.model_json_schema()
        params.pop("title", None)
        return {"type": "function", "function": {
            "name": self.name, "description": self.description, "parameters": params}}


@dataclass(frozen=True)
class ToolOutcome:
    """One call's outcome: `result` is what is recorded and replayed to the
    model (an `error` key when refused or failed); `arguments` the validated
    arguments (None when they did not validate)."""

    result: dict[str, object]
    arguments: dict[str, object] | None
    write_class: WriteClass
    evidence_ids: tuple[str, ...] = ()

    @property
    def error(self) -> str | None:
        e = self.result.get("error")
        return str(e) if e is not None else None


@dataclass
class ToolRegistry:
    tools: dict[str, RegisteredTool] = field(default_factory=dict)
    # S7: agents may call read-only tools only (design §13.2). S8 lifts this
    # for controlled writes behind S6 Approvals.
    allow_writes: bool = False

    def register(self, tool: RegisteredTool) -> None:
        if tool.name in self.tools:
            raise ValueError(f"duplicate tool {tool.name!r}")
        self.tools[tool.name] = tool

    def for_specialist(self, specialist: str) -> list[RegisteredTool]:
        return [t for t in self.tools.values() if specialist in t.allowed
                and (self.allow_writes or t.write_class is WriteClass.READ_ONLY)]

    def schemas_for(self, specialist: str) -> list[dict[str, object]]:
        return [t.schema for t in self.for_specialist(specialist)]

    async def call(self, specialist: str, name: str, arguments: Mapping[str, object],
                   env: ToolEnv) -> ToolOutcome:
        tool = self.tools.get(name)
        if tool is None:
            return ToolOutcome({"error": f"unknown tool {name!r}"}, None, WriteClass.READ_ONLY)
        if specialist not in tool.allowed:
            return ToolOutcome({"error": f"tool {name!r} is not available to the "
                                f"{specialist} agent"}, None, tool.write_class)
        if tool.write_class is not WriteClass.READ_ONLY and not self.allow_writes:
            return ToolOutcome({"error": f"tool {name!r} writes data; agents may only "
                                "read"}, None, tool.write_class)
        try:
            args = tool.args.model_validate(dict(arguments))
        except ValidationError as exc:
            errors = "; ".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}"
                               for e in exc.errors()[:5])
            return ToolOutcome({"error": f"invalid arguments for {name!r}: {errors}"}, None,
                               tool.write_class)
        validated = args.model_dump(mode="json")
        try:
            result = await tool.run(args, env)
        except Exception as exc:  # noqa: BLE001 -- a failed tool is a result, not a crash
            log.warning("agent_tool.failed", tool=name, error=repr(exc))
            await env.session.rollback()
            return ToolOutcome({"error": f"tool {name!r} failed: {type(exc).__name__}: {exc}"},
                               validated, tool.write_class)
        return ToolOutcome(result.data, validated, tool.write_class, result.evidence_ids)


# --------------------------------------------------------------------------
# Result shapes
# --------------------------------------------------------------------------


def evidence_view(e: Evidence) -> dict[str, object]:
    """One Evidence as an agent sees it: identity, location, basis and the
    content (clipped)."""
    body = evidence_body(e)
    content = str(body.get("content") or "")
    if len(content) > EVIDENCE_CONTENT_CHARS:
        content = content[:EVIDENCE_CONTENT_CHARS] + " [...clipped; inspect_evidence for all]"
    return {k: body[k] for k in ("evidence_id", "kind", "doc_id", "doc_key", "version",
                                  "company_id",
                                  "fiscal_year", "page", "section", "basis", "table_index",
                                  "links", "value")} | {"content": content}


def _evidence_result(evidence: Sequence[Evidence], **extra: object) -> ToolResult:
    return ToolResult({**extra, "evidence": [evidence_view(e) for e in evidence]},
                      tuple(e.evidence_id for e in evidence))


def _dec(value: Decimal | None) -> str | None:
    return None if value is None else format(value, "f")


def fact_evidence_id(f: FinancialFact) -> str:
    """The Evidence id for a Financial fact's selected value: the Report's
    `fact` Evidence when the value is its CURRENT column (that is what a fact
    id names), else the printed line it was read from (a comparative column,
    which states both years)."""
    o = f.selected
    if o.column is Column.CURRENT:
        return fact_ref(o.doc_id, o.basis, o.concept).id
    return line_item_evidence_id(o) or fact_ref(o.doc_id, o.basis, o.concept).id


def fact_body(f: FinancialFact) -> dict[str, object]:
    o = f.selected
    return {
        "company_id": f.company_id, "concept": f.concept, "fiscal_year": f.fiscal_year,
        "basis": f.basis, "status": f.status.value, "value": _dec(o.value),
        "printed": o.printed, "unit": o.unit.label, "label": o.label,
        "doc_id": o.doc_id, "doc_key": o.doc_key, "page": o.page,
        "evidence_id": fact_evidence_id(f), "restated": f.restated,
        "sources_differ": f.disagreement is not None,
    }


# --------------------------------------------------------------------------
# Research tools
# --------------------------------------------------------------------------


class ResolveCompanyArgs(_Args):
    name: Annotated[str, StringConstraints(min_length=1, max_length=200)]


async def _resolve_company(args: BaseModel, env: ToolEnv) -> ToolResult:
    a = ResolveCompanyArgs.model_validate(args)
    res = await CompanyRegistry(env.session, env.store).resolve_company(a.name)
    return ToolResult({
        "query": a.name,
        "company": None if res.company is None else {
            "company_id": res.company.id, "name": res.company.name, "cin": res.company.cin},
        "reports": [{"doc_id": r.doc_id, "fiscal_year": r.fiscal_year,
                     "bases": list(r.bases_present), "status": r.processing_status}
                    for r in res.reports],
        "candidates": [{"company_id": c.id, "name": c.name} for c in res.candidates][:10],
    })


class SearchCompanyDocumentsArgs(_Args):
    query: _Query
    company_id: _Id | None = None
    fiscal_years: list[_FY] = Field(default_factory=list, max_length=10)
    basis: _Basis | None = None
    k: int = Field(default=8, ge=1, le=MAX_K)


def _bases(basis: str | None) -> tuple[str, ...]:
    # Narrative text outside every statement region is `unknown`: a
    # basis-scoped search keeps it, or management discussion disappears.
    return (basis, "unknown") if basis else ()


async def _search_company_documents(args: BaseModel, env: ToolEnv) -> ToolResult:
    a = SearchCompanyDocumentsArgs.model_validate(args)
    scope = Scope.model_validate({"company_id": a.company_id or env.company_id,
                                  "fiscal_years": a.fiscal_years, "bases": _bases(a.basis)})
    pkg = await env.retrieval().retrieve(RetrievalRequest(query=a.query, scope=scope, k=a.k))
    return _evidence_result(pkg.evidence[: a.k], paths=[
        {"path": p.path, "status": p.status, "reason": p.reason} for p in pkg.paths])


class SearchDocumentSectionsArgs(_Args):
    query: _Query
    doc_id: _Id
    k: int = Field(default=6, ge=1, le=MAX_K)


async def _search_document_sections(args: BaseModel, env: ToolEnv) -> ToolResult:
    a = SearchDocumentSectionsArgs.model_validate(args)
    scope = Scope(doc_ids=(a.doc_id,), kinds=(EvidenceKind.PASSAGE,))
    pkg = await env.retrieval().retrieve(RetrievalRequest(
        query=a.query, scope=scope, k=a.k, paths=(RetrievalPath.HYBRID,)))
    return _evidence_result(pkg.evidence[: a.k])


class SearchFinancialTablesArgs(_Args):
    query: _Query
    company_id: _Id | None = None
    doc_id: _Id | None = None
    fiscal_years: list[_FY] = Field(default_factory=list, max_length=10)
    basis: _Basis | None = None
    k: int = Field(default=6, ge=1, le=MAX_K)


async def _search_financial_tables(args: BaseModel, env: ToolEnv) -> ToolResult:
    a = SearchFinancialTablesArgs.model_validate(args)
    scope = Scope.model_validate({
        "company_id": None if a.doc_id else (a.company_id or env.company_id),
        "doc_ids": (a.doc_id,) if a.doc_id else (), "fiscal_years": a.fiscal_years,
        "bases": _bases(a.basis),
        "kinds": (EvidenceKind.TABLE, EvidenceKind.TABLE_CELL)})
    pkg = await env.retrieval().retrieve(RetrievalRequest(query=a.query, scope=scope, k=a.k))
    return _evidence_result(pkg.evidence[: a.k])


class GetDocumentPageArgs(_Args):
    doc_id: _Id
    page: int = Field(ge=1, le=10_000)


async def _inspect(env: ToolEnv, evidence_id: str) -> ToolResult:
    found = await env.retrieval().inspect(evidence_id)
    if found is None:
        return ToolResult({"error": f"no Evidence {evidence_id!r}"})
    context = {k: v for k, v in found.context.items() if k in ("cell", "fact", "references")}
    return _evidence_result([found.evidence], context=context)


async def _get_document_page(args: BaseModel, env: ToolEnv) -> ToolResult:
    a = GetDocumentPageArgs.model_validate(args)
    return await _inspect(env, f"{a.doc_id}:p{a.page}")


class GetTableDetailsArgs(_Args):
    evidence_id: _EvidenceId = Field(description="a table or table_cell Evidence id")


async def _get_table_details(args: BaseModel, env: ToolEnv) -> ToolResult:
    a = GetTableDetailsArgs.model_validate(args)
    return await _inspect(env, a.evidence_id)


class InspectEvidenceArgs(_Args):
    evidence_id: _EvidenceId


async def _inspect_evidence(args: BaseModel, env: ToolEnv) -> ToolResult:
    a = InspectEvidenceArgs.model_validate(args)
    return await _inspect(env, a.evidence_id)


class GetNoteReferencesArgs(_Args):
    evidence_id: _EvidenceId | None = Field(
        default=None, description="a statement or note line_item Evidence id")
    doc_id: _Id | None = None
    note_ref: Annotated[str, StringConstraints(pattern=r"^[^\s:]{1,64}$")] | None = None


async def _get_note_references(args: BaseModel, env: ToolEnv) -> ToolResult:
    a = GetNoteReferencesArgs.model_validate(args)
    if a.evidence_id:
        target = StructuralTarget(target="references", evidence_id=a.evidence_id)
        scope = Scope()
    elif a.doc_id and a.note_ref:
        target = StructuralTarget(target="note", note_ref=a.note_ref)
        scope = Scope(doc_ids=(a.doc_id,))
    else:
        return ToolResult({"error": "give a line_item evidence_id, or a doc_id and note_ref"})
    pkg = await env.retrieval().retrieve(RetrievalRequest(
        targets=(target,), scope=scope, paths=(RetrievalPath.STRUCTURAL,)))
    return _evidence_result(pkg.evidence)


class GetFinancialFactArgs(_Args):
    concept: _Tag
    fiscal_year: _FY
    basis: _Basis = "consolidated"
    company_id: _Id | None = None


async def _get_financial_fact(args: BaseModel, env: ToolEnv) -> ToolResult:
    a = GetFinancialFactArgs.model_validate(args)
    company = a.company_id or env.company_id
    if company is None:
        return ToolResult({"error": "no Company: resolve_company first, or pass company_id"})
    fact, gap, _checks = await env.facts().fact(company_id=company, concept=a.concept,
                                                fiscal_year=a.fiscal_year, basis=a.basis)
    if fact is None:
        return ToolResult({"fact": None, "gap": None if gap is None else {
            "concept": gap.concept, "fiscal_year": gap.fiscal_year, "reason": gap.reason.value}})
    body = fact_body(fact)
    return ToolResult({"fact": body}, (str(body["evidence_id"]),))


class CalculateMetricArgs(_Args):
    metric: _Tag
    fiscal_years: list[_FY] = Field(min_length=1, max_length=10)
    basis: _Basis = "consolidated"
    company_id: _Id | None = None


async def _calculate_metric(args: BaseModel, env: ToolEnv) -> ToolResult:
    a = CalculateMetricArgs.model_validate(args)
    company = a.company_id or env.company_id
    if company is None:
        return ToolResult({"error": "no Company: resolve_company first, or pass company_id"})
    try:
        results = await env.facts().calculate(metric=a.metric, company_id=company,
                                              fiscal_years=a.fiscal_years, basis=a.basis)
    except FinancialFactsError as exc:
        return ToolResult({"error": str(exc)})
    evidence = sorted({fact_evidence_id(i.fact) for r in results for i in r.inputs})
    return ToolResult({"results": [{
        "metric": r.metric, "fiscal_year": r.fiscal_year, "basis": r.basis,
        "status": r.status.value, "value": _dec(r.value), "unit": r.unit,
        "formula": r.formula, "reasons": list(r.reasons), "warnings": list(r.warnings),
        "inputs": [{"name": i.name, "concept": i.concept, "fiscal_year": i.fiscal_year,
                    "value": _dec(i.fact.selected.value), "unit": i.fact.selected.unit.label,
                    "evidence_id": fact_evidence_id(i.fact)} for i in r.inputs],
    } for r in results], "evidence_ids": evidence}, tuple(evidence))


class CompareConceptArgs(_Args):
    concept: _Tag
    basis: _Basis = "consolidated"
    fiscal_years: list[_FY] = Field(default_factory=list, max_length=10)
    company_id: _Id | None = None


async def _compare_concept(args: BaseModel, env: ToolEnv) -> ToolResult:
    a = CompareConceptArgs.model_validate(args)
    company = a.company_id or env.company_id
    if company is None:
        return ToolResult({"error": "no Company: resolve_company first, or pass company_id"})
    result = await env.facts().history(company_id=company, concepts=[a.concept], basis=a.basis,
                                       fiscal_years=a.fiscal_years or None)
    facts = [fact_body(f) for f in result.facts]
    return ToolResult({
        "facts": facts,
        "gaps": [{"fiscal_year": g.fiscal_year, "reason": g.reason.value} for g in result.gaps],
    }, tuple(str(f["evidence_id"]) for f in facts))


_BOTH: Final = frozenset({RESEARCH, VERIFICATION})
_RESEARCH_ONLY: Final = frozenset({RESEARCH})


def research_registry() -> ToolRegistry:
    """The S7 registry: every tool read-only (design §13.2)."""
    reg = ToolRegistry()
    specs: Iterable[tuple[str, str, type[BaseModel], Executor, frozenset[str]]] = (
        ("resolve_company",
         "Resolve a Company name, alias, exchange code or CIN to the one Company it names, "
         "with its Reports by Fiscal year (or the candidates to choose between).",
         ResolveCompanyArgs, _resolve_company, _RESEARCH_ONLY),
        ("search_company_documents",
         "Search a Company's Reports (statements, notes, management discussion) for "
         "passages and tables matching a query. Scope by fiscal_years and basis.",
         SearchCompanyDocumentsArgs, _search_company_documents, _RESEARCH_ONLY),
        ("search_document_sections",
         "Search the text sections of ONE Report (doc_id) for passages matching a query.",
         SearchDocumentSectionsArgs, _search_document_sections, _RESEARCH_ONLY),
        ("search_financial_tables",
         "Search the financial tables of a Company's Reports (or one Report) for tables "
         "and cells matching a query.",
         SearchFinancialTablesArgs, _search_financial_tables, _RESEARCH_ONLY),
        ("get_document_page", "The text of one page of one Report.",
         GetDocumentPageArgs, _get_document_page, _BOTH),
        ("get_table_details",
         "A table (or one cell) in full: every row and column header, by Evidence id.",
         GetTableDetailsArgs, _get_table_details, _BOTH),
        ("get_note_references",
         "The notes a statement line refers to (by its line_item Evidence id), or one note "
         "by doc_id and note_ref.",
         GetNoteReferencesArgs, _get_note_references, _RESEARCH_ONLY),
        ("inspect_evidence", "Any Evidence id with its full context.",
         InspectEvidenceArgs, _inspect_evidence, _BOTH),
        ("get_financial_fact",
         "FDI's stored value for one Concept (taxonomy tag, e.g. RFOGRS revenue, PATR profit "
         "after tax) in one Fiscal year and basis, with the Evidence it comes from.",
         GetFinancialFactArgs, _get_financial_fact, _BOTH),
        ("calculate_metric",
         "Compute a Metric (e.g. net_profit_margin, revenue_growth, operating_margin, "
         "current_ratio) exactly, from FDI's Financial facts. Never do arithmetic yourself.",
         CalculateMetricArgs, _calculate_metric, _BOTH),
        ("compare_concept_across_reports",
         "One Concept across every Fiscal year the Company's Reports cover, oldest first.",
         CompareConceptArgs, _compare_concept, _RESEARCH_ONLY),
    )
    for name, description, args, run, allowed in specs:
        reg.register(RegisteredTool(name=name, description=description, args=args,
                                    write_class=WriteClass.READ_ONLY, allowed=allowed, run=run))
    return reg
