"""Research reports (S8, design §4.7 / §10, ADR-0013): the Reporting agent,
its tools, and the `research_report` graph an Invitee's request runs as.

The Reporting agent's context is ONE Research session's verified Findings,
their Evidence snapshots, and nothing else -- it has no retrieval tool. It
writes through one controlled-write tool, `save_research_report`, whose
executor builds the structured body, checks the rule (`validate_body`: every
figure is a verified Claim's value, every paragraph cites one) and refuses a
body that breaks it -- the model may correct it once. If no valid body is
saved within the tool budget, FDI saves its own deterministic one, so a
report never fails for the model's prose and never overstates.

Saving is idempotent per run (`research_report.run_id`): a resumed run that
saves again finds its report ready and changes nothing. Exports (Markdown and
HTML) are rendered from the body and stored in MinIO; downloads go through
the presigned-URL path.
"""

import asyncio
import json
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Annotated, Final, TypedDict

import openai
import structlog
from langgraph.graph import END, START, StateGraph
from langgraph.types import RetryPolicy
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.core.agent_plan import json_object
from fdi.core.agent_runtime import (
    Budget,
    EventType,
    RunStatus,
    WriteClass,
    event,
    tool_argument_summary,
    tool_result_preview,
)
from fdi.core.llm_call import REPAIR, Operation
from fdi.core.research_report import (
    KIND_GUIDANCE,
    KIND_LABELS,
    Citation,
    CitedClaim,
    ReportBody,
    ReportKind,
    body_from_model,
    body_to_dict,
    deterministic_body,
    number_claims,
    render_html,
    render_markdown,
    validate_body,
)
from fdi.pipeline.agent_prompts import as_data
from fdi.pipeline.agent_runs import (
    AgentRunService,
    GraphSpec,
    RunCancelled,
    RunContext,
    RunOutcome,
    RunRejected,
    Submitted,
    traced_node,
)
from fdi.pipeline.agent_tool_registry import (
    REPORTING,
    RegisteredTool,
    ToolEnv,
    ToolOutcome,
    ToolRegistry,
    ToolResult,
    _Args,
)
from fdi.pipeline.jobs import JobHandlerRegistry, JobRef, JobRejected
from fdi.pipeline.spend import SpendCap
from fdi.platform.db.models import (
    AgentRunRow,
    AgentToolInvocationRow,
    ResearchReportRow,
)
from fdi.platform.db.research_repository import ResearchRepository
from fdi.platform.storage.artifact_store import ArtifactStore

log = structlog.get_logger(__name__)

RESEARCH_REPORT_GRAPH: Final = "research_report"
SOURCE_REPORTING: Final = "agent_reporting"
# Model turns the Reporting agent gets to save a valid body (one correction).
WRITE_ATTEMPTS: Final = 2
EXPORT_PREFIX: Final = "research-reports"
FORMATS: Final = {"markdown": ("md", "text/markdown; charset=utf-8"),
                  "html": ("html", "text/html; charset=utf-8")}
_TRANSIENT: Final = (openai.APIConnectionError, openai.APITimeoutError, openai.RateLimitError,
                     openai.InternalServerError, ConnectionError, TimeoutError)


# --------------------------------------------------------------------------
# The Reporting agent's context
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class ReportContext:
    claims: tuple[CitedClaim, ...]
    not_verified: tuple[Mapping[str, object], ...]
    findings: int


async def report_context(session: AsyncSession, session_id: str) -> ReportContext:
    """The session's verified Claims, numbered, with where each Evidence was
    found (its snapshot), and what did not verify."""
    repo = ResearchRepository(session)
    findings = await repo.findings(session_id)
    citations = {s.evidence_id: Citation(
        evidence_id=s.evidence_id, doc_id=s.doc_id, doc_key=s.doc_key,
        fiscal_year=s.fiscal_year, page=s.page, section=s.section,
        row_label=_opt(s.location.get("row_label")),
        column_header=_opt(s.location.get("column_header")))
        for s in await repo.snapshots(session_id) if s.found}
    numbered, not_verified = number_claims(
        [{"title": f.title, "claims": f.claims} for f in findings], citations)
    return ReportContext(tuple(numbered), tuple(not_verified), len(findings))


def _opt(value: object) -> str | None:
    return str(value) if isinstance(value, str) and value else None


def claims_for_model(ctx: ReportContext) -> list[dict[str, object]]:
    return [{"n": c.n, "claim": c.text, "kind": c.claim.get("kind"),
             "value": c.claim.get("value"), "unit": c.claim.get("unit"),
             "fiscal_year": c.claim.get("fiscal_year"), "basis": c.claim.get("basis"),
             "finding": c.finding} for c in ctx.claims]


# --------------------------------------------------------------------------
# Saving (shared by the tool and the deterministic fallback)
# --------------------------------------------------------------------------


def export_key(report_id: str, fmt: str) -> str:
    return f"{EXPORT_PREFIX}/{report_id}/report.{FORMATS[fmt][0]}"


async def save_body(session: AsyncSession, store: ArtifactStore, report: ResearchReportRow,
                    body: ReportBody) -> dict[str, str]:
    """Render, store the exports, mark the report ready. The caller commits."""
    exports: dict[str, str] = {}
    for fmt, render in (("markdown", render_markdown), ("html", render_html)):
        key = export_key(report.id, fmt)
        text = render(body, generated_from=report.session_id)
        await store.put_bytes(key, text.encode("utf-8"), FORMATS[fmt][1])
        exports[fmt] = key
    await ResearchRepository(session).finish_report(
        report.id, status="ready", body=body_to_dict(body), exports=exports, title=body.title)
    return exports


# --------------------------------------------------------------------------
# Tools
# --------------------------------------------------------------------------


class _NoArgs(_Args):
    pass


class ParagraphArgs(_Args):
    text: Annotated[str, StringConstraints(min_length=1, max_length=3_000)]
    claims: list[int] = Field(default_factory=list, max_length=40)


class SectionArgs(_Args):
    heading: Annotated[str, StringConstraints(min_length=1, max_length=200)]
    paragraphs: list[ParagraphArgs] = Field(min_length=1, max_length=12)


class SaveReportArgs(_Args):
    title: Annotated[str, StringConstraints(min_length=1, max_length=200)]
    sections: list[SectionArgs] = Field(min_length=1, max_length=12)


async def _report_of(env: ToolEnv) -> ResearchReportRow | None:
    if env.run_id is None:
        return None
    return await ResearchRepository(env.session).report_for_run(env.run_id)


async def _read_session(args: BaseModel, env: ToolEnv) -> ToolResult:
    if env.research_session_id is None:
        return ToolResult({"error": "this run has no Research session"})
    ctx = await report_context(env.session, env.research_session_id)
    return ToolResult({"findings": ctx.findings, "verified_claims": claims_for_model(ctx),
                       "not_verified": [dict(n) for n in ctx.not_verified]},
                      tuple(dict.fromkeys(c.evidence_id for x in ctx.claims
                                          for c in x.citations)))


async def _save_report(args: BaseModel, env: ToolEnv) -> ToolResult:
    a = SaveReportArgs.model_validate(args)
    report = await _report_of(env)
    if report is None or env.research_session_id is None:
        return ToolResult({"error": "this run is not writing a Research report"})
    if report.status == "ready":
        return ToolResult({"research_report_id": report.id, "status": "ready",
                           "note": "already saved"})
    ctx = await report_context(env.session, env.research_session_id)
    body = body_from_model(a.model_dump(), kind=ReportKind(report.kind), title=report.title,
                           claims=ctx.claims, not_verified=ctx.not_verified)
    if body is None:
        return ToolResult({"error": "the report has no section with a paragraph"})
    problems = validate_body(body)
    if problems:
        return ToolResult({"error": "the report breaks FDI's rule and was not saved: "
                                    + "; ".join(problems[:8])})
    await save_body(env.session, env.store, report, body)
    return ToolResult({"research_report_id": report.id, "status": "ready",
                       "sections": len(body.sections)})


def reporting_tools() -> list[RegisteredTool]:
    only = frozenset({REPORTING})
    return [
        RegisteredTool("read_research_session",
                       "The Research session's verified Claims (numbered) and what did not "
                       "verify -- the only material a report may use.",
                       _NoArgs, WriteClass.READ_ONLY, only, _read_session),
        RegisteredTool("save_research_report",
                       "Save the report: a title and sections of paragraphs, each listing the "
                       "claim numbers it rests on. Refused (with the reasons) if any figure "
                       "is not a cited verified claim's value.",
                       SaveReportArgs, WriteClass.CONTROLLED_WRITE, only, _save_report),
    ]


# --------------------------------------------------------------------------
# The writer (the research_report graph and the supervisor's reporting task)
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Written:
    report_id: str
    status: str
    fallback: bool
    sections: int


class ReportWriter:
    """One Reporting task: model turns calling `save_research_report`
    through the registry (recorded like every tool call), then FDI's
    deterministic body if none was saved."""

    def __init__(self, registry: ToolRegistry) -> None:
        self._registry = registry

    def _env(self, ctx: RunContext, s: AsyncSession, session_id: str, key: str) -> ToolEnv:
        return ToolEnv(session=s, store=ctx.deps.store, user_id=ctx.user_id,
                       run_id=ctx.run_id, write_key=key, research_session_id=session_id,
                       eval_run=ctx.eval_run)

    async def write(self, ctx: RunContext, *, session_id: str, task_id: str | None,
                    step_base: int, instructions: str = "") -> Written:
        async with ctx.session() as s:
            report = await ResearchRepository(s).report_for_run(ctx.run_id)
            if report is None:
                raise RunRejected("no Research report row for this run")
            report_id, status, title = report.id, report.status, report.title
            kind = ReportKind(report.kind)
            stored_instructions = report.instructions
            rctx = await report_context(s, session_id)
            await s.rollback()
        if status == "ready":
            return Written(report_id, "ready", False, 0)
        made = {(r.step, r.tool_call_id): r for r in await ctx.invocations()}
        prompt = ctx.prompt("research_report")
        messages: list[dict[str, object]] = [
            {"role": "system", "content": prompt.text},
            {"role": "user", "content": json.dumps({
                "report_kind": KIND_LABELS[kind], "guidance": KIND_GUIDANCE[kind],
                "title": title, "instructions": instructions or stored_instructions,
            }, ensure_ascii=False) + "\n" + as_data({
                "verified_claims": claims_for_model(rctx),
                "not_verified_count": len(rctx.not_verified)})},
        ]
        if rctx.claims:
            for attempt in range(WRITE_ATTEMPTS):
                step = step_base + attempt
                key = f"{step}:report"
                row = made.get((step, key))
                if row is None:
                    stop = await ctx.guard("tool", task_tool_calls=attempt)
                    if stop is not None:
                        break
                    meta = prompt.meta(Operation.REPORT_WRITE, agent=REPORTING,
                                       task_id=task_id, step=step,
                                       attempt_of=REPAIR if attempt else None,
                                       json_reply=True)
                    resp = await ctx.complete(messages, [], meta=meta, source=SOURCE_REPORTING)
                    await ctx.record_model_step(resp.usage, step=step, source=SOURCE_REPORTING,
                                                meta=meta, count_step=False, agent=REPORTING)
                    proposed = json_object(resp.content) or {}
                    row = await self._call(ctx, session_id, task_id, step, key,
                                           "save_research_report", proposed)
                if row.status == "completed" and isinstance(row.result, Mapping) \
                        and row.result.get("status") == "ready":
                    sections = row.result.get("sections")
                    return Written(report_id, "ready", False,
                                   sections if isinstance(sections, int) else 0)
                messages += [
                    {"role": "assistant", "content": json.dumps(row.arguments or {})},
                    {"role": "user", "content": f"Not saved: {row.error or row.result}. "
                                                "Correct it and reply with the JSON only."}]
        # FDI's own body: verified Claims only, by construction.
        body = deterministic_body(kind, title, rctx.claims, rctx.not_verified)
        async with ctx.session() as s:
            fresh = await ResearchRepository(s).report_for_run(ctx.run_id)
            assert fresh is not None
            if fresh.status != "ready":
                await save_body(s, ctx.deps.store, fresh, body)
            await s.commit()
        log.info("research_report.fallback_body", run_id=ctx.run_id, report_id=report_id)
        return Written(report_id, "ready", True, len(body.sections))

    async def _call(self, ctx: RunContext, session_id: str, task_id: str | None, step: int,
                    key: str, name: str, arguments: Mapping[str, object]
                    ) -> AgentToolInvocationRow:
        # The arguments are the model's draft: shown only as their shape.
        shown = {"call_id": key, "task_id": task_id,
                 "args": tool_argument_summary(arguments, quote_text=False)}
        await ctx.emit(event(EventType.TOOL_STARTED, tool=name, step=step, agent=REPORTING,
                             **shown))
        started = asyncio.get_running_loop().time()
        async with ctx.session() as s:
            outcome: ToolOutcome = await self._registry.call(
                REPORTING, name, arguments, self._env(ctx, s, session_id, key), approved=True)
            if outcome.error is None:
                await s.commit()
            else:
                await s.rollback()
        duration_ms = int((asyncio.get_running_loop().time() - started) * 1000)
        row = AgentToolInvocationRow(
            id=str(uuid.uuid4()), run_id=ctx.run_id, task_id=task_id, step=step, ordinal=0,
            tool_call_id=key, tool=name, write_class=outcome.write_class.value,
            arguments=outcome.arguments if outcome.arguments is not None else dict(arguments),
            status="failed" if outcome.error else "completed", result=outcome.result,
            error=outcome.error, evidence_count=0, duration_ms=duration_ms)
        await ctx.record_tool_call(row, event(
            EventType.TOOL_COMPLETED, tool=name, step=step, ok=outcome.error is None,
            duration_ms=duration_ms, evidence=0, agent=REPORTING,
            preview=tool_result_preview(outcome.result), **shown))
        return row


# --------------------------------------------------------------------------
# The research_report graph: an Invitee's "generate a report from my session"
# --------------------------------------------------------------------------


class ReportState(TypedDict, total=False):
    written: dict[str, object]


def _retry_on(exc: Exception) -> bool:
    return isinstance(exc, _TRANSIENT) and not isinstance(exc, RunCancelled)


class ResearchReportGraph:
    name = RESEARCH_REPORT_GRAPH

    def __init__(self, registry: ToolRegistry | None = None) -> None:
        if registry is None:
            from fdi.pipeline.agent_registry import agent_registry

            registry = agent_registry()
        self._writer = ReportWriter(registry)

    def budget(self, base: Budget, params: Mapping[str, object]) -> Budget:
        return base

    def recursion_limit(self, budget: Budget) -> int:
        return 10

    def tasks(self, request: str) -> Sequence[tuple[str, str]]:
        return [(REPORTING, "Write the Research report")]

    def initial_state(self, run: AgentRunRow) -> dict[str, object]:
        return {"written": {}}

    def build(self, ctx: RunContext) -> StateGraph:  # type: ignore[type-arg]
        retry = RetryPolicy(max_attempts=ctx.budget.max_retries_per_task + 1,
                            retry_on=_retry_on)

        async def write(state: ReportState) -> dict[str, object]:
            session_id = ctx.research_session_id
            if session_id is None:
                raise RunRejected("the Research session was deleted")
            w = await self._writer.write(ctx, session_id=session_id, task_id=ctx.task_id,
                                         step_base=0,
                                         instructions=str(ctx.params.get("instructions") or ""))
            await ctx.emit(event(EventType.REPORT_SAVED, report_id=w.report_id,
                                 fallback=w.fallback))
            return {"written": {"report_id": w.report_id, "status": w.status,
                                "fallback": w.fallback, "sections": w.sections}}

        g: StateGraph = StateGraph(ReportState)  # type: ignore[type-arg]
        g.add_node("write", traced_node("write", write), retry_policy=retry)
        g.add_edge(START, "write")
        g.add_edge("write", END)
        return g

    async def outcome(self, ctx: RunContext, final: Mapping[str, object]) -> RunOutcome:
        w = final.get("written") if isinstance(final.get("written"), Mapping) else {}
        assert isinstance(w, Mapping)
        result = {"kind": "research_report", "research_report_id": w.get("report_id"),
                  "status": w.get("status"), "fallback": bool(w.get("fallback"))}
        return RunOutcome(status=RunStatus.COMPLETED, result=result, job_result=result,
                          versions={**ctx.pinned.as_record(),
                                    "graph": RESEARCH_REPORT_GRAPH})


# --------------------------------------------------------------------------
# Submitting
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class ReportSubmitted:
    report_id: str
    run: Submitted


async def submit_report(
    session: AsyncSession, spec: GraphSpec, *, user_id: str, session_id: str, kind: ReportKind,
    title: str | None, instructions: str, base_budget: Budget, correlation_id: str,
    api_job_id: str | None = None, spend_cap: SpendCap | None = None,
) -> ReportSubmitted:
    """Create the report (`generating`) and the Agent run that writes it, in
    the caller's transaction. The session must be the caller's."""
    from fdi.pipeline.research import ResearchService

    research = await ResearchService(session).get(session_id, user_id)
    if kind is ReportKind.CUSTOM and not instructions.strip():
        raise RunRejected("a custom report needs instructions")
    repo = ResearchRepository(session)
    report = await repo.create_report(
        session_id=session_id, user_id=user_id, kind=kind.value,
        title=(title or f"{KIND_LABELS[kind]}: {research.title}")[:200],
        instructions=instructions.strip()[:4_000])
    submitted = await AgentRunService.submit(
        session, spec, user_id=user_id,
        request=f"Write a {KIND_LABELS[kind].lower()} from Research session {research.title}",
        params={"kind": kind.value, "instructions": instructions.strip()[:4_000],
                "report_id": report.id},
        base_budget=base_budget, correlation_id=correlation_id, api_job_id=api_job_id,
        company_id=research.company_id, research_session_id=session_id, spend_cap=spend_cap)
    await repo.attach_run(report.id, submitted.run_id)
    return ReportSubmitted(report.id, submitted)


# --------------------------------------------------------------------------
# The `research_report` API job kind (S8; R3.2: registered with the generic
# job runner).
# --------------------------------------------------------------------------


async def _research_report(params: dict[str, object], services: object,
                           ref: JobRef) -> object:
    """A Research report's job is finished by its Agent run (S8): its outbox
    row names the run, never this handler. A message that reaches here was
    published under the wrong topic -- refuse it rather than guess."""
    raise JobRejected("a research_report job is executed by its Agent run")


def register_job_handlers(registry: JobHandlerRegistry) -> None:
    registry.register("research_report", _research_report)
