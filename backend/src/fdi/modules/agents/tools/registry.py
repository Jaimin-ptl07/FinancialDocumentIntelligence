"""The agents' tool registry (S7/S8, design §4.2 / §13.2, ADR-0011, ADR-0013).

One registry, one shape per tool: a name, the description the model reads,
Pydantic-validated arguments, a write class, the specialists allowed to call
it, an optional Approval gate, and an executor whose result maps to Evidence.
Every agent tool call goes through `ToolRegistry.call`, which refuses -- with
a structured error the model can read, never an exception -- a tool the
calling specialist may not use, a write tool when the registry admits none (a
read-only registry), a write the Invitee has not approved when it needs an
Approval, and arguments that do not validate.

Write classes (design §13.2): `read_only` tools never write;
`controlled_write` tools write within the calling Invitee's own data, keyed
for idempotency (`agent_write`); a call is `consequential` -- and pauses the
run for an S6 Approval -- when the tool always is, or when its gate says this
particular call is (an overwrite of a reviewed value, a costly extraction).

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
    find_concepts                 S5 FinancialFactService.find_concepts
    get_financial_fact            S5 FinancialFactService.fact
    calculate_metric              S5 FinancialFactService.calculate
    calculate_formula             S5 FinancialFactService.fact + agents' formula arithmetic
    compare_concept_across_reports S5 FinancialFactService.history

Report text in a result is DATA: the agent's prompt says so, and the runtime
wraps every tool result in a labelled data block before the model sees it.
"""

import asyncio
import json
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import TYPE_CHECKING, Annotated, Final, Literal

import structlog
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from fdi.infrastructure.storage.artifact_store import ArtifactStore
from fdi.modules.agents.domain.formula import Formula, Operand, Term, evaluate, render
from fdi.modules.agents.domain.responses import TOOL_RESULT_MAX_CHARS, tool_message_content
from fdi.modules.agents.domain.runtime import WriteClass
from fdi.modules.companies import CompanyRegistry
from fdi.modules.extraction import ExtractorClient
from fdi.modules.facts import FinancialFactsError, FinancialFactService
from fdi.modules.facts.domain.calculation import CATALOGUE
from fdi.modules.facts.domain.concept_search import search_concepts
from fdi.modules.facts.domain.evidence import (
    Evidence,
    EvidenceKind,
    RetrievalPath,
    evidence_body,
    fact_ref,
    parse_evidence_id,
)
from fdi.modules.facts.domain.financial_facts import Column, Concept, FinancialFact
from fdi.modules.facts.domain.metric_search import search_metrics
from fdi.modules.facts.domain.projection import line_item_evidence_id
from fdi.modules.retrieval import (
    NOTE_REFERENCE_KINDS,
    EmbeddingClient,
    EvidencePackage,
    RetrievalRequest,
    RetrievalService,
    Scope,
    StructuralTarget,
    VectorStore,
)
from fdi.observability import tracing

if TYPE_CHECKING:
    from fdi.modules.llmops import PinnedVersions

log = structlog.get_logger(__name__)

RESEARCH: Final = "research"
VERIFICATION: Final = "verification"
# S8's specialists (design §4.3-§4.5, §4.7).
EXTRACTION: Final = "extraction"
ANALYTICS: Final = "analytics"
COMPARISON: Final = "comparison"
REPORTING: Final = "reporting"

# What the model sees of one Evidence's content: enough to read a passage or
# a table, bounded so one search cannot flood the conversation.
EVIDENCE_CONTENT_CHARS: Final = 1_500
MAX_K: Final = 20

# How long one tool call may run (S10: half the default 120 s lease). Long
# enough for the slowest healthy search, so hitting it means a store is not
# answering; the model gets an error result and the run goes on.
TOOL_TIMEOUT_SECONDS: Final = 60.0

_Id = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
_FY = Annotated[str, StringConstraints(pattern=r"^FY\d{4}(-\d{2})?$")]
_Tag = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.-]{1,64}$")]
_Query = Annotated[str, StringConstraints(min_length=2, max_length=500)]
_EvidenceId = Annotated[str, StringConstraints(min_length=3, max_length=512)]
_Basis = Literal["consolidated", "standalone"]


@dataclass(frozen=True)
class ToolEnv:
    """What a tool may use: the run's own session and FDI's services; for a
    write, who it is made for, the run and the call's idempotency key."""

    session: AsyncSession
    store: ArtifactStore
    embedder: EmbeddingClient | None = None
    vector_store: VectorStore | None = None
    company_id: str | None = None
    # UX3: a scope of several Companies -- a search naming no Company or
    # Report reads these Reports (theirs) rather than every Report FDI holds.
    scope_doc_ids: tuple[str, ...] = ()
    user_id: str | None = None
    run_id: str | None = None
    write_key: str | None = None
    research_session_id: str | None = None
    session_factory: "async_sessionmaker[AsyncSession] | None" = None
    extractor: "ExtractorClient | None" = None
    # An extraction reading more Field x Report cells than this asks first.
    extraction_approval_cells: int = 20
    # The run's pinned prompt and model versions (registry R2, spec sec 5.2):
    # an extraction the run makes plans and reads with these, not with the
    # client's settings. None: the in-code prompts and the client's model.
    pinned: "PinnedVersions | None" = None
    # Registry R4: the call is made by an `llm_eval` job's run. Such a run is
    # read-only (every write tool refuses) and bills under `eval_` sources.
    eval_run: bool = False

    def retrieval(self) -> RetrievalService:
        return RetrievalService(session=self.session, store=self.store, embedder=self.embedder,
                                vector_store=self.vector_store)

    def facts(self) -> FinancialFactService:
        return FinancialFactService(session=self.session, store=self.store)


@dataclass(frozen=True)
class ToolResult:
    data: dict[str, object]
    evidence_ids: tuple[str, ...] = ()


class Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


Executor = Callable[[BaseModel, ToolEnv], Awaitable[ToolResult]]


@dataclass(frozen=True)
class Gate:
    """Why this call needs the Invitee's Approval before it runs: the action
    named on the Approval, the call's effective write class, and a flat
    summary of what it would do (shown to the Invitee, never model prose)."""

    action: str
    write_class: WriteClass
    summary: Mapping[str, object] = field(default_factory=dict)
    # UX4 (#85): why the Invitee is asked, and what it would cost or change,
    # as deterministic sentences the inline Approval card shows.
    reason: str = ""
    impact: str | None = None


def consequential_reason(tool: str) -> str:
    """Why a consequential write waits for the Invitee (UX4, #85)."""
    return (f"{tool.replace('_', ' ')} changes data FDI holds and cannot be undone by "
            "the agent, so it waits for your decision.")


GateCheck = Callable[[BaseModel, ToolEnv], Awaitable[Gate | None]]


@dataclass(frozen=True)
class RegisteredTool:
    name: str
    description: str
    args: type[BaseModel]
    write_class: WriteClass
    allowed: frozenset[str]
    run: Executor
    # For a controlled write: decides per call whether it needs an Approval.
    gate: GateCheck | None = None
    # None: unbounded here, because its own steps are (`run_extraction`).
    timeout_s: float | None = TOOL_TIMEOUT_SECONDS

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

    def _admit(self, specialist: str, name: str, arguments: Mapping[str, object]
               ) -> tuple[RegisteredTool, BaseModel] | ToolOutcome:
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
        return tool, args

    def write_class_of(self, name: str) -> WriteClass:
        tool = self.tools.get(name)
        return tool.write_class if tool is not None else WriteClass.READ_ONLY

    async def gate(self, specialist: str, name: str, arguments: Mapping[str, object],
                   env: ToolEnv) -> Gate | None:
        """Does this call need an Approval before it runs? A call the registry
        would refuse anyway (unknown, not allowed, invalid) needs none -- it is
        refused. A consequential tool always does; a controlled write when its
        gate says so."""
        admitted = self._admit(specialist, name, arguments)
        if isinstance(admitted, ToolOutcome):
            return None
        tool, args = admitted
        if env.eval_run and tool.write_class is not WriteClass.READ_ONLY:
            return None  # refused by `call`: an eval run never asks for an Approval
        if tool.write_class is WriteClass.CONSEQUENTIAL_WRITE:
            return Gate(action=name, write_class=WriteClass.CONSEQUENTIAL_WRITE,
                        summary=args.model_dump(mode="json"),
                        reason=consequential_reason(name))
        if tool.gate is not None:
            try:
                return await tool.gate(args, env)
            except Exception as exc:  # noqa: BLE001 -- `call` refuses it with the error
                log.warning("agent_tool.gate_failed", tool=name, error=repr(exc))
                await env.session.rollback()
        return None

    async def call(self, specialist: str, name: str, arguments: Mapping[str, object],
                   env: ToolEnv, *, approved: bool = False) -> ToolOutcome:
        """Make one call. `approved`: the Invitee approved it (the caller
        checked `gate` and held the Approval); a call that needs an Approval
        and has none is refused, never made.

        One `agent.tool` span per call (S10): the tool, the specialist, the
        write class, whether it succeeded and how much Evidence it returned.
        O2 adds its context provenance -- which Evidence and Reports it put
        in front of the model, and how much of the result the model saw.
        Arguments and the result are content (`tracing.content`)."""
        with tracing.span("agent.tool", {"fdi.tool": name, "fdi.specialist": specialist}) as s:
            outcome = await self._call(specialist, name, arguments, env, approved=approved)
            tracing.set_attributes(s, {
                "fdi.write_class": outcome.write_class.value,
                "fdi.tool.ok": outcome.error is None,
                "fdi.tool.error_kind": _error_kind(outcome.error),
                "fdi.evidence_count": len(outcome.evidence_ids),
                "fdi.approval": "approved" if approved else "none",
                "fdi.outside_scope": False,
                **tool_provenance(outcome.result, outcome.evidence_ids)})
            if tracing.content_enabled():
                tracing.content(s, "fdi.content.arguments",
                                json.dumps(dict(arguments), ensure_ascii=False, default=str))
                tracing.content(s, "fdi.content.result", tool_message_content(outcome.result))
            return outcome

    async def _call(self, specialist: str, name: str, arguments: Mapping[str, object],
                    env: ToolEnv, *, approved: bool) -> ToolOutcome:
        admitted = self._admit(specialist, name, arguments)
        if isinstance(admitted, ToolOutcome):
            return admitted
        tool, args = admitted
        validated = args.model_dump(mode="json")
        if env.eval_run and tool.write_class is not WriteClass.READ_ONLY:
            return ToolOutcome({"error": eval_refusal(name)}, validated, tool.write_class)
        if not approved:
            try:
                gated = tool.write_class is WriteClass.CONSEQUENTIAL_WRITE or (
                    tool.gate is not None and await tool.gate(args, env) is not None)
            except Exception as exc:  # noqa: BLE001 -- an unknown cost is not approved
                await env.session.rollback()
                return ToolOutcome({"error": f"tool {name!r} failed: {type(exc).__name__}: "
                                    f"{exc}"}, validated, tool.write_class)
            if gated:
                return ToolOutcome({"error": f"tool {name!r} needs the Invitee's Approval"},
                                   validated, WriteClass.CONSEQUENTIAL_WRITE)
        limit = asyncio.timeout(tool.timeout_s)
        try:
            async with limit:
                try:
                    result = await tool.run(args, env)
                except Exception as exc:
                    if tool.write_class is not WriteClass.READ_ONLY or not _lost_connection(exc):
                        raise
                    # Once, within the same limit. A read is safe to repeat;
                    # a write may have landed before its connection dropped.
                    log.warning("agent_tool.retried", tool=name, error=repr(exc))
                    await env.session.rollback()
                    result = await tool.run(args, env)
        except Exception as exc:  # noqa: BLE001 -- a failed tool is a result, not a crash
            if isinstance(exc, TimeoutError) and limit.expired():
                log.warning("agent_tool.timed_out", tool=name, timeout_s=tool.timeout_s)
                await env.session.rollback()
                return ToolOutcome(
                    {"error": f"tool {name!r} timed out after {tool.timeout_s:g} s"},
                    validated, tool.write_class)
            log.warning("agent_tool.failed", tool=name, error=repr(exc))
            await env.session.rollback()
            return ToolOutcome({"error": f"tool {name!r} failed: {type(exc).__name__}: {exc}"},
                               validated, tool.write_class)
        return ToolOutcome(result.data, validated, tool.write_class, result.evidence_ids)


def _lost_connection(exc: Exception) -> bool:
    """A dependency dropped or refused the connection. Milvus and MinIO calls
    are already retried by their clients; this is mostly Postgres."""
    return isinstance(exc, ConnectionError) or (
        isinstance(exc, DBAPIError) and exc.connection_invalidated)


def eval_refusal(name: str) -> str:
    """What a write tool answers in an eval run (registry R4): an eval
    compares answers; it never changes FDI's data (spec sec 2)."""
    return (f"tool {name!r} is not available in an eval run: it writes data, and an "
            "eval only reads")


def tool_provenance(result: object, evidence_ids: Sequence[str]) -> dict[str, object]:
    """An `agent.tool` span's provenance (O2, spec §5.3): the Evidence ids
    the call returned and their distinct Reports (an Evidence id begins with
    its doc id), and the size of the copy the model sees -- cut at
    TOOL_RESULT_MAX_CHARS, which `fdi.result_truncated` says happened.
    Identifiers and counts only; the tracer bounds the lists."""
    seen = tool_message_content(result)
    doc_ids = list(dict.fromkeys(i.split(":", 1)[0] for i in evidence_ids if ":" in i))
    return {"fdi.evidence_ids": list(evidence_ids), "fdi.doc_ids": doc_ids,
            "fdi.result_chars": len(seen),
            "fdi.result_truncated": len(json.dumps(result, default=str)) > TOOL_RESULT_MAX_CHARS}


def _error_kind(error: str | None) -> str | None:
    """A refusal or failure as a fixed category, for spans and metrics (the
    message itself can quote model output)."""
    if error is None:
        return None
    for prefix, kind in (("unknown tool", "unknown_tool"), ("invalid arguments", "invalid"),
                         ("needs the Invitee's Approval", "needs_approval"),
                         ("timed out after", "timeout")):
        if error.startswith(prefix) or prefix in error:
            return kind
    if "is not available to the" in error:
        return "not_allowed"
    if "agents may only read" in error:
        return "write_refused"
    return "failed"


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


def dec(value: Decimal | None) -> str | None:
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
        "basis": f.basis, "status": f.status.value, "value": dec(o.value),
        "printed": o.printed, "unit": o.unit.label, "label": o.label,
        "doc_id": o.doc_id, "doc_key": o.doc_key, "page": o.page,
        "evidence_id": fact_evidence_id(f), "restated": f.restated,
        "sources_differ": f.disagreement is not None,
    }


# --------------------------------------------------------------------------
# Research tools
# --------------------------------------------------------------------------


class ResolveCompanyArgs(Args):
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
        # Near misses of a misspelled name: ask the Invitee, never pick one.
        "did_you_mean": [{"company_id": c.id, "name": c.name} for c in res.suggestions][:5],
    })


class SearchCompanyDocumentsArgs(Args):
    query: _Query
    company_id: _Id | None = None
    fiscal_years: list[_FY] = Field(default_factory=list, max_length=10)
    basis: _Basis | None = None
    k: int = Field(default=8, ge=1, le=MAX_K)


def _bases(basis: str | None) -> tuple[str, ...]:
    # Narrative text outside every statement region is `unknown`: a
    # basis-scoped search keeps it, or management discussion disappears.
    return (basis, "unknown") if basis else ()


def _default_docs(company_id: str | None, env: ToolEnv) -> tuple[str, ...]:
    return env.scope_doc_ids if company_id is None else ()


async def _search_company_documents(args: BaseModel, env: ToolEnv) -> ToolResult:
    a = SearchCompanyDocumentsArgs.model_validate(args)
    company = a.company_id or env.company_id
    scope = Scope.model_validate({"company_id": company,
                                  "doc_ids": _default_docs(company, env),
                                  "fiscal_years": a.fiscal_years, "bases": _bases(a.basis)})
    pkg = await env.retrieval().retrieve(RetrievalRequest(query=a.query, scope=scope, k=a.k))
    return _evidence_result(pkg.evidence[: a.k], paths=[
        {"path": p.path, "status": p.status, "reason": p.reason} for p in pkg.paths])


def _degraded(pkg: EvidencePackage) -> dict[str, object]:
    """The paths' outcomes when one failed: without them a store that is down
    reads as a search that found nothing."""
    if not any(p.status == "degraded" for p in pkg.paths):
        return {}
    return {"paths": [{"path": p.path, "status": p.status, "reason": p.reason}
                      for p in pkg.paths]}


class SearchDocumentSectionsArgs(Args):
    query: _Query
    doc_id: _Id
    k: int = Field(default=6, ge=1, le=MAX_K)


async def _search_document_sections(args: BaseModel, env: ToolEnv) -> ToolResult:
    a = SearchDocumentSectionsArgs.model_validate(args)
    scope = Scope(doc_ids=(a.doc_id,), kinds=(EvidenceKind.PASSAGE,))
    pkg = await env.retrieval().retrieve(RetrievalRequest(
        query=a.query, scope=scope, k=a.k, paths=(RetrievalPath.HYBRID,)))
    return _evidence_result(pkg.evidence[: a.k], **_degraded(pkg))


class SearchFinancialTablesArgs(Args):
    query: _Query
    company_id: _Id | None = None
    doc_id: _Id | None = None
    fiscal_years: list[_FY] = Field(default_factory=list, max_length=10)
    basis: _Basis | None = None
    k: int = Field(default=6, ge=1, le=MAX_K)


async def _search_financial_tables(args: BaseModel, env: ToolEnv) -> ToolResult:
    a = SearchFinancialTablesArgs.model_validate(args)
    company = None if a.doc_id else (a.company_id or env.company_id)
    scope = Scope.model_validate({
        "company_id": company,
        "doc_ids": (a.doc_id,) if a.doc_id else _default_docs(company, env),
        "fiscal_years": a.fiscal_years,
        "bases": _bases(a.basis),
        "kinds": (EvidenceKind.TABLE, EvidenceKind.TABLE_CELL)})
    pkg = await env.retrieval().retrieve(RetrievalRequest(query=a.query, scope=scope, k=a.k))
    return _evidence_result(pkg.evidence[: a.k], **_degraded(pkg))


class GetDocumentPageArgs(Args):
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


class GetTableDetailsArgs(Args):
    evidence_id: _EvidenceId = Field(description="a table or table_cell Evidence id")


async def _get_table_details(args: BaseModel, env: ToolEnv) -> ToolResult:
    a = GetTableDetailsArgs.model_validate(args)
    return await _inspect(env, a.evidence_id)


class InspectEvidenceArgs(Args):
    evidence_id: _EvidenceId


async def _inspect_evidence(args: BaseModel, env: ToolEnv) -> ToolResult:
    a = InspectEvidenceArgs.model_validate(args)
    return await _inspect(env, a.evidence_id)


class GetNoteReferencesArgs(Args):
    evidence_id: _EvidenceId | None = Field(
        default=None, description="a line_item, table, table_cell or fact Evidence id")
    doc_id: _Id | None = None
    # A printed note number ("24", "2.1(a)", "4A"). S10: identifier-shaped
    # only -- the tool-security suite refuses path, SQL and template shapes.
    note_ref: Annotated[str, StringConstraints(
        pattern=r"^[A-Za-z0-9][A-Za-z0-9.()_-]{0,31}$")] | None = Field(
        default=None, description="the printed note number only, e.g. '24' or '2.1(a)'")


# A table's lines can cite many notes; each comes back with up to
# EVIDENCE_CONTENT_CHARS of text, so the result stays under TOOL_RESULT_MAX_CHARS.
MAX_NOTE_REFERENCES: Final = 12

_NOTE_REFERENCES_USAGE = (
    "give evidence_id as a line_item, table, table_cell or fact Evidence id (a table "
    "follows every line in it; get_table_details or inspect_evidence show a table's "
    "line_item ids), or give doc_id and note_ref (the printed note number, e.g. '24'); "
    "to read a note Evidence id itself, use inspect_evidence")


async def _get_note_references(args: BaseModel, env: ToolEnv) -> ToolResult:
    a = GetNoteReferencesArgs.model_validate(args)
    if a.evidence_id:
        ref = parse_evidence_id(a.evidence_id)
        if ref is None or ref.kind not in NOTE_REFERENCE_KINDS:
            kind = "a malformed Evidence id" if ref is None else f"a {ref.kind.value} id"
            return ToolResult({"error": f"{a.evidence_id!r} is {kind}: {_NOTE_REFERENCES_USAGE}"})
        found = await env.retrieval().note_references(a.evidence_id)
    elif a.doc_id and a.note_ref:
        pkg = await env.retrieval().retrieve(RetrievalRequest(
            targets=(StructuralTarget(target="note", note_ref=a.note_ref),),
            scope=Scope(doc_ids=(a.doc_id,)), paths=(RetrievalPath.STRUCTURAL,)))
        found = list(pkg.evidence)
    else:
        return ToolResult({"error": _NOTE_REFERENCES_USAGE})
    if len(found) > MAX_NOTE_REFERENCES:
        return _evidence_result(found[:MAX_NOTE_REFERENCES],
                                omitted_notes=len(found) - MAX_NOTE_REFERENCES)
    return _evidence_result(found)


class FindConceptsArgs(Args):
    query: _Query = Field(description="what the line is called, e.g. 'total income', "
                                      "'basic EPS', 'finance costs'")
    limit: int = Field(default=8, ge=1, le=20)


def concept_body(c: Concept) -> dict[str, object]:
    return {"concept": c.tag, "name": c.name, "statement": c.statement}


async def _find_concepts(args: BaseModel, env: ToolEnv) -> ToolResult:
    a = FindConceptsArgs.model_validate(args)
    found = await env.facts().find_concepts(a.query, limit=a.limit)
    return ToolResult({"concepts": [concept_body(c) for c in found]})


async def unknown_concept(env: ToolEnv, tag: str) -> ToolResult | None:
    """The error a Concept-taking tool returns for a tag that is not in the
    taxonomy -- with the Concepts it most likely meant -- or None for a known
    tag. An unknown tag must never come back as a gap: a gap says the Report
    does not disclose the line, and the agent would conclude so. With no
    Concept seeded at all there is nothing to check against: None."""
    concepts = await env.facts().concepts()
    if not concepts or tag in concepts:
        return None
    return ToolResult({
        "error": f"unknown concept {tag!r}: not a taxonomy tag. Use one of did_you_mean, "
                 "or find_concepts to look the tag up by name. A ratio, margin or growth "
                 "rate is a Metric (calculate_metric), not a Concept.",
        "did_you_mean": [concept_body(c) for c in search_concepts(tag, concepts, limit=5)],
    })


class GetFinancialFactArgs(Args):
    concept: _Tag
    fiscal_year: _FY
    basis: _Basis = "consolidated"
    company_id: _Id | None = None


async def _get_financial_fact(args: BaseModel, env: ToolEnv) -> ToolResult:
    a = GetFinancialFactArgs.model_validate(args)
    company = a.company_id or env.company_id
    if company is None:
        return ToolResult({"error": "no Company: resolve_company first, or pass company_id"})
    if (refused := await unknown_concept(env, a.concept)) is not None:
        return refused
    fact, gap, _checks = await env.facts().fact(company_id=company, concept=a.concept,
                                                fiscal_year=a.fiscal_year, basis=a.basis)
    if fact is None:
        return ToolResult({"fact": None, "gap": None if gap is None else {
            "concept": gap.concept, "fiscal_year": gap.fiscal_year, "basis": gap.basis,
            "reason": gap.reason.value}})
    body = fact_body(fact)
    return ToolResult({"fact": body}, (str(body["evidence_id"]),))


def unknown_metric(name: str) -> ToolResult | None:
    """The error a Metric-taking tool returns for a name not in the catalogue --
    with the Metrics it most likely meant and every name it could use -- or
    None for a known name. Not every role may call list_metrics (Verification
    may not), so the catalogue's names travel with the error."""
    if name in CATALOGUE:
        return None
    return ToolResult({
        "error": f"unknown metric {name!r}: not in FDI's Metric catalogue. Use one of "
                 "did_you_mean, or a name from available. A single reported line item "
                 "is a Concept (get_financial_fact), not a Metric.",
        "did_you_mean": [{"metric": m.name, "label": m.label, "formula": m.formula}
                         for m in search_metrics(name, limit=3)],
        "available": sorted(CATALOGUE),
    })


class CalculateMetricArgs(Args):
    metric: _Tag
    fiscal_years: list[_FY] = Field(min_length=1, max_length=10)
    basis: _Basis = "consolidated"
    company_id: _Id | None = None


async def _calculate_metric(args: BaseModel, env: ToolEnv) -> ToolResult:
    a = CalculateMetricArgs.model_validate(args)
    company = a.company_id or env.company_id
    if company is None:
        return ToolResult({"error": "no Company: resolve_company first, or pass company_id"})
    if (refused := unknown_metric(a.metric)) is not None:
        return refused
    try:
        results = await env.facts().calculate(metric=a.metric, company_id=company,
                                              fiscal_years=a.fiscal_years, basis=a.basis)
    except FinancialFactsError as exc:
        return ToolResult({"error": str(exc)})
    evidence = sorted({fact_evidence_id(i.fact) for r in results for i in r.inputs})
    gaps: list[dict[str, object]] = []
    for r in results:
        for reason in r.reasons:
            missing = _missing_input(reason)
            if missing is None:
                continue
            concept, fiscal_year = missing
            _fact, gap, _checks = await env.facts().fact(
                company_id=r.company_id, concept=concept, fiscal_year=fiscal_year,
                basis=r.basis)
            if gap is not None:
                gaps.append(_gap_body(r.company_id, gap.concept, gap.fiscal_year, gap.basis,
                                      gap.reason.value))
    return ToolResult({"gaps": gaps, "results": [{
        "metric": r.metric, "company_id": r.company_id, "fiscal_year": r.fiscal_year,
        "basis": r.basis,
        "status": r.status.value, "value": dec(r.value), "unit": r.unit,
        "formula": r.formula, "reasons": list(r.reasons), "warnings": list(r.warnings),
        "inputs": [{"name": i.name, "concept": i.concept, "fiscal_year": i.fiscal_year,
                    "value": dec(i.fact.selected.value), "unit": i.fact.selected.unit.label,
                    "evidence_id": fact_evidence_id(i.fact)} for i in r.inputs],
    } for r in results], "evidence_ids": evidence}, tuple(evidence))


def _missing_input(reason: str) -> tuple[str, str] | None:
    """(Concept, Fiscal year) of a Metric's `missing_input:<name>:<C1|C2> <FY>`
    reason -- its first candidate Concept -- or None for any other reason."""
    kind, _, rest = reason.partition(":")
    concepts, _, fiscal_year = rest.partition(":")[2].rpartition(" ")
    if kind != "missing_input" or not concepts or " " in concepts or not fiscal_year:
        return None
    return concepts.split("|")[0], fiscal_year


def _gap_body(company_id: str, concept: str, fiscal_year: str, basis: str,
              reason: str) -> dict[str, object]:
    return {"company_id": company_id, "concept": concept, "fiscal_year": fiscal_year,
            "basis": basis, "reason": reason}


class FormulaTermArgs(Args):
    concept: _Tag = Field(description="an exact taxonomy tag (see find_concepts)")
    fiscal_year: _FY
    basis: _Basis = "consolidated"
    company_id: _Id | None = Field(default=None, description="default: the run's Company")
    sign: Literal["+", "-"] = "+"


class CalculateFormulaArgs(Args):
    numerator: list[FormulaTermArgs] = Field(
        min_length=1, max_length=10,
        description="the terms to add (sign +) or subtract (sign -)")
    denominator: list[FormulaTermArgs] = Field(
        default_factory=list, max_length=10,
        description="terms to divide by; empty for a sum or difference")
    percent: bool = Field(default=False, description="a ratio x 100")


async def _calculate_formula(args: BaseModel, env: ToolEnv) -> ToolResult:
    a = CalculateFormulaArgs.model_validate(args)
    terms: list[list[Term]] = [[], []]
    for side, given in ((0, a.numerator), (1, a.denominator)):
        for g in given:
            company = g.company_id or env.company_id
            if company is None:
                return ToolResult({"error": "no Company: resolve_company first, or pass "
                                            "company_id in every term"})
            if (refused := await unknown_concept(env, g.concept)) is not None:
                return refused
            terms[side].append(Term(g.concept, company, g.fiscal_year, g.basis,
                                    -1 if g.sign == "-" else 1))
    formula = Formula(numerator=tuple(terms[0]), denominator=tuple(terms[1]),
                      percent=a.percent)
    operands: dict[tuple[str, str, str, str], Operand | None] = {}
    inputs: list[dict[str, object]] = []
    gaps: list[dict[str, object]] = []
    for t in formula.terms:
        if t.key in operands:
            continue
        fact, gap, _checks = await env.facts().fact(
            company_id=t.company_id, concept=t.concept, fiscal_year=t.fiscal_year,
            basis=t.basis)
        if fact is None or fact.value is None:
            operands[t.key] = None
            if gap is not None:
                gaps.append(_gap_body(t.company_id, gap.concept, gap.fiscal_year, gap.basis,
                                      gap.reason.value))
            continue
        operands[t.key] = Operand(fact.value, fact.unit)
        inputs.append({"concept": t.concept, "company_id": t.company_id,
                       "fiscal_year": t.fiscal_year, "basis": t.basis,
                       "value": dec(fact.value), "unit": fact.unit.label,
                       "evidence_id": fact_evidence_id(fact)})
    result = evaluate(formula, operands)
    evidence = [str(i["evidence_id"]) for i in inputs]
    return ToolResult({
        "status": "ok" if result.value is not None else "not_computable",
        "metric": render(formula), "value": dec(result.value), "unit": result.unit,
        "reasons": list(result.reasons), "inputs": inputs, "gaps": gaps,
        "evidence_ids": evidence,
    }, tuple(evidence))


class CompareConceptArgs(Args):
    concept: _Tag
    basis: _Basis = "consolidated"
    fiscal_years: list[_FY] = Field(default_factory=list, max_length=10)
    company_id: _Id | None = None


async def _compare_concept(args: BaseModel, env: ToolEnv) -> ToolResult:
    a = CompareConceptArgs.model_validate(args)
    company = a.company_id or env.company_id
    if company is None:
        return ToolResult({"error": "no Company: resolve_company first, or pass company_id"})
    if (refused := await unknown_concept(env, a.concept)) is not None:
        return refused
    result = await env.facts().history(company_id=company, concepts=[a.concept], basis=a.basis,
                                       fiscal_years=a.fiscal_years or None)
    facts = [fact_body(f) for f in result.facts]
    return ToolResult({
        "facts": facts,
        "gaps": [{"fiscal_year": g.fiscal_year, "reason": g.reason.value} for g in result.gaps],
    }, tuple(str(f["evidence_id"]) for f in facts))


@dataclass(frozen=True)
class ReportedGap:
    """A Financial fact a fact tool reported absent (#140): for which Company
    (None: the run's), Concept tag, Fiscal year and basis, and why (a facts
    `GapReason` value)."""

    company_id: str | None
    concept: str
    fiscal_year: str
    basis: str
    reason: str


def reported_gaps(tool: str, arguments: Mapping[str, object],
                  result: Mapping[str, object]) -> list[ReportedGap]:
    """The gaps one recorded call of a fact tool reported, read from its
    arguments and result as `_get_financial_fact` / `_compare_concept` shape
    them. Any other tool, a refused or failed call, or a fact: none."""
    if not isinstance(result, Mapping) or result.get("error") is not None:
        return []
    company = arguments.get("company_id")
    company_id = company if isinstance(company, str) else None
    basis = str(arguments.get("basis") or "consolidated")
    if tool == "get_financial_fact":
        raw = [result.get("gap")] if result.get("fact") is None else []
    elif tool in ("compare_concept_across_reports", "calculate_metric", "calculate_formula"):
        gaps = result.get("gaps")
        raw = list(gaps) if isinstance(gaps, list) else []
    else:
        return []
    out: list[ReportedGap] = []
    for g in raw:
        if not isinstance(g, Mapping):
            continue
        concept = g.get("concept") or arguments.get("concept")
        fiscal_year, reason = g.get("fiscal_year"), g.get("reason")
        if not (isinstance(concept, str) and isinstance(fiscal_year, str)
                and isinstance(reason, str)):
            continue
        owner = g.get("company_id")
        out.append(ReportedGap(company_id=owner if isinstance(owner, str) else company_id,
                               concept=concept,
                               fiscal_year=fiscal_year,
                               basis=str(g.get("basis") or basis), reason=reason))
    return out


_BOTH: Final = frozenset({RESEARCH, VERIFICATION})
_RESEARCH_ONLY: Final = frozenset({RESEARCH})
# S8: who else may use the research tools (design §4.4/§4.5, story 25).
_INSPECT: Final = frozenset({RESEARCH, VERIFICATION, ANALYTICS, COMPARISON})
_FACTS: Final = frozenset({RESEARCH, VERIFICATION, ANALYTICS, COMPARISON})
_HISTORY: Final = frozenset({RESEARCH, ANALYTICS, COMPARISON})
_RESOLVE: Final = frozenset({RESEARCH, COMPARISON})
_CROSS_DOCUMENT: Final = frozenset({RESEARCH, COMPARISON})
# FDI computes every derived figure; Verification recomputes to reconcile.
# The Research agent computes too (F-AN-6): a lookup ("TCS's net profit
# margin") runs ONE Research task, which, unable to compute, answered with
# the margin's inputs. The Analytics agent still owns multi-Metric analysis.
_METRICS: Final = frozenset({RESEARCH, ANALYTICS, VERIFICATION})


def research_registry() -> ToolRegistry:
    """The read-only research tools (design §13.2), with the specialists
    allowed each. `fdi.modules.research.tools.specialists.agent_registry` adds S8's
    specialist tools, writes included."""
    reg = ToolRegistry()
    specs: Iterable[tuple[str, str, type[BaseModel], Executor, frozenset[str]]] = (
        ("resolve_company",
         "Resolve a Company name, alias, exchange code or CIN to the one Company it names, "
         "with its Reports by Fiscal year (or the candidates to choose between).",
         ResolveCompanyArgs, _resolve_company, _RESOLVE),
        ("search_company_documents",
         "Search a Company's Reports (statements, notes, management discussion) for "
         "passages and tables matching a query. Scope by fiscal_years and basis.",
         SearchCompanyDocumentsArgs, _search_company_documents, _CROSS_DOCUMENT),
        ("search_document_sections",
         "Search the text sections of ONE Report (doc_id) for passages matching a query.",
         SearchDocumentSectionsArgs, _search_document_sections, _RESEARCH_ONLY),
        ("search_financial_tables",
         "Search the financial tables of a Company's Reports (or one Report) for tables "
         "and cells matching a query.",
         SearchFinancialTablesArgs, _search_financial_tables, _CROSS_DOCUMENT),
        ("get_document_page", "The text of one page of one Report.",
         GetDocumentPageArgs, _get_document_page, _BOTH),
        ("get_table_details",
         "A table (or one cell) in full: every row and column header, by Evidence id.",
         GetTableDetailsArgs, _get_table_details, _INSPECT),
        ("get_note_references",
         "The notes a statement line cites, by Evidence id: a line_item (that line), a "
         "table (every line in it), a table_cell (its row's line) or a fact (the line it "
         "was read from); or one note by doc_id and note_ref (the printed note number).",
         GetNoteReferencesArgs, _get_note_references, _RESEARCH_ONLY),
        ("inspect_evidence", "Any Evidence id with its full context.",
         InspectEvidenceArgs, _inspect_evidence, _INSPECT),
        ("find_concepts",
         "Look up taxonomy Concepts by what the line is called ('total income', 'basic EPS', "
         "'finance costs'): each Concept's tag, name and statement, best match first. Call "
         "it before get_financial_fact or compare_concept_across_reports whenever you are "
         "not certain of the tag: tags are opaque codes and cannot be guessed.",
         FindConceptsArgs, _find_concepts, _FACTS),
        ("get_financial_fact",
         "FDI's stored value for one Concept in one Fiscal year and basis, with the Evidence "
         "it comes from. `concept` is an exact taxonomy tag (e.g. RFOGRS gross revenue from "
         "operations, PATR profit after tax); find any other tag with find_concepts.",
         GetFinancialFactArgs, _get_financial_fact, _FACTS),
        ("calculate_metric",
         "Compute a Metric exactly, from FDI's Financial facts. Never do arithmetic "
         "yourself. Metrics: " + ", ".join(sorted(CATALOGUE)) + ". A result that is not "
         "computable names its missing inputs.",
         CalculateMetricArgs, _calculate_metric, _METRICS),
        ("calculate_formula",
         "Compute any other sum, difference or ratio of Financial facts exactly (total "
         "income less total expenses, a total across Companies, one line's share of "
         "another): signed terms, optionally divided by more terms, optionally as a "
         "percent. Use calculate_metric for a Metric it names. Claim the result with "
         "`metric` and `value` exactly as returned. Never do arithmetic yourself.",
         CalculateFormulaArgs, _calculate_formula, _FACTS),
        ("compare_concept_across_reports",
         "One Concept (an exact taxonomy tag; see find_concepts) across every Fiscal year "
         "the Company's Reports cover, oldest first.",
         CompareConceptArgs, _compare_concept, _HISTORY),
    )
    for name, description, args, run, allowed in specs:
        reg.register(RegisteredTool(name=name, description=description, args=args,
                                    write_class=WriteClass.READ_ONLY, allowed=allowed, run=run))
    return reg
