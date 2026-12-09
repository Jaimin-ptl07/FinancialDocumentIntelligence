"""The supervisor graph: plan, delegate, verify, answer, record (S7/S8,
design §4.1 / §3.2, ADR-0011 / ADR-0012 / ADR-0013).

    context -> understand -> scope -> plan -> work* -> verify -> synthesize -> record [-> report]
                    |           |                ^         |
                    +-----------+-> (clarify | refuse)     +-- one more research
                                                               round if key figures
                                                               did not verify

* `context` reads what the run starts from: the Conversation's recent messages
  and verified Claims, and -- in a Research session -- the session's verified
  Findings (design §5.4).
* `understand` (one model call) classifies the request -- lookup,
  investigation, out of scope, needs clarification -- and names the Company,
  Fiscal years and basis it is about.
* `scope` resolves those names through the Company registry (S2): an
  ambiguous Company becomes a clarifying question, never a guess.
* `plan` is one Research task for a lookup; for an investigation the model
  proposes Agent tasks for the registered specialists -- research,
  extraction, analytics, comparison, reporting -- with dependencies, which
  `fdi.modules.agents.domain.plan` validates. A reporting task is deferred to `report`.
* `work` advances every running task one step per superstep, at most
  `max_parallel_tasks` at once: first the tool calls its last model turn asked
  for (through the tool registry, which enforces each specialist's
  permissions; a write that needs the Invitee's Approval pauses the run here),
  then its next model turn. A task ends with findings as Claims, each tied to
  Evidence ids, or at its tool budget.
* `verify` checks every new Claim: figures deterministically (lookup against
  Evidence, Financial facts and recomputed Metrics), qualitative Claims by a
  model judging the cited Evidence text only. Key figures that fail get ONE
  more research round when the budget allows.
* `synthesize` writes the answer from verified Claims only, and the answer
  policy (`fdi.modules.agents.domain.answer_policy`) rejects any unverified figure in it.
* `record` saves the run's Findings, Evidence snapshots and Metric /
  comparison results into its Research session -- idempotent by key.
* `report` writes the Research report a reporting task asked for, from the
  session's verified Findings only (`fdi.pipeline.research_reports`).

Tool calls run in the superstep AFTER the model turn that asked for them, from
the state checkpointed in between: a step that pauses for an Approval re-runs
the same calls when resumed -- never a fresh model turn that might ask for
different ones. State holds the plan, each task's tool calls (not their
results -- those are on `agent_tool_invocation`) and the Claims; Report
content never enters it.
"""

import asyncio
import json
import re
import uuid
from collections.abc import Awaitable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, Final, Literal, TypedDict

import openai
import structlog
from langgraph.graph import END, START, StateGraph
from langgraph.types import RetryPolicy, interrupt
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from fdi.core.research import TaskOutput, assemble_findings
from fdi.core.research_report import ReportKind
from fdi.modules.agents.domain.answer_policy import enforce, not_verified_section, render_answer
from fdi.modules.agents.domain.claims import (
    Claim,
    ClaimKind,
    ClaimStatus,
    QualitativeVerdict,
    VerificationSummary,
    claim_body,
    claim_from_body,
    figures_in,
    verify_qualitative,
)
from fdi.modules.agents.domain.conversations import answer_chunks
from fdi.modules.agents.domain.plan import (
    Intent,
    PlanError,
    PlannedTask,
    assemble_memory,
    plan_from_body,
    ready,
    single_task_plan,
    validate_plan,
)
from fdi.modules.agents.domain.responses import fence_report_data, tool_message_content
from fdi.modules.agents.domain.runtime import (
    ApprovalStatus,
    Budget,
    EventType,
    RunStatus,
    StopReason,
    TaskStatus,
    WriteClass,
    event,
    task_title,
    tool_argument_summary,
    tool_result_preview,
)
from fdi.modules.agents.prompts import Prompt, as_data
from fdi.modules.agents.repositories.conversations import ConversationRepository
from fdi.modules.agents.repositories.runs import AgentRunRepository
from fdi.modules.agents.runtime.runs import (
    ConversationReply,
    RunCancelled,
    RunContext,
    RunOutcome,
    traced_node,
)
from fdi.modules.agents.tools.registry import (
    ANALYTICS,
    COMPARISON,
    EXTRACTION,
    REPORTING,
    RESEARCH,
    VERIFICATION,
    ToolEnv,
    ToolRegistry,
)
from fdi.modules.companies import CompanyRegistry
from fdi.modules.companies.domain.issuer import fiscal_year_period
from fdi.modules.documents.models import Document
from fdi.modules.facts import FinancialFactService
from fdi.modules.retrieval import RetrievalService
from fdi.observability import tracing
from fdi.pipeline.agent_registry import agent_registry
from fdi.pipeline.research import ResearchService
from fdi.pipeline.research_reports import ReportWriter
from fdi.pipeline.verification import ask_citation, citations_for, evidence_views, verify_figures
from fdi.platform.db.models import AgentRunRow, AgentToolInvocationRow
from fdi.platform.db.research_repository import ResearchRepository
from fdi.shared.llm.call import REPAIR, SPECIALIST_TURNS, Operation, json_object

log = structlog.get_logger(__name__)

SUPERVISOR_GRAPH: Final = "supervisor"
SUPERVISOR: Final = "supervisor"
RESEARCH_AGENT: Final = RESEARCH
SOURCE_SUPERVISOR: Final = "agent_supervisor"
SOURCE_RESEARCH: Final = "agent_research"
SOURCE_VERIFICATION: Final = "agent_verification"
# The specialists a plan may delegate to (design §3.2).
SPECIALISTS: Final = (RESEARCH, EXTRACTION, ANALYTICS, COMPARISON, REPORTING)
# The tool-using specialists: each runs the same loop with its own prompt
# (by name: the run's pinned version is used, registry R2), tools and usage
# source.
AGENT_PROMPTS: Final[Mapping[str, str]] = {
    RESEARCH: "research", EXTRACTION: "extraction",
    ANALYTICS: "analytics", COMPARISON: "comparison",
}
SOURCES: Final[Mapping[str, str]] = {
    RESEARCH: SOURCE_RESEARCH, EXTRACTION: "agent_extraction",
    ANALYTICS: "agent_analytics", COMPARISON: "agent_comparison",
}
# Extra research rounds after verification when key figures failed.
EXTRA_RESEARCH_ROUNDS: Final = 1
# The most tasks one plan may hold (the dispatch budget also bounds it; the
# verification task and the extra round need dispatches too).
MAX_PLANNED_TASKS: Final = 5
# A task's iteration cap above its tool budget: room to report findings.
_FINISH_ITERATIONS: Final = 2
# Tool-call steps of a deferred reporting task (never collide with planned
# tasks' ordinal * 1000 + iteration).
_REPORT_STEP: Final = 900_000
_TRANSIENT: Final = (openai.APIConnectionError, openai.APITimeoutError, openai.RateLimitError,
                     openai.InternalServerError, ConnectionError, TimeoutError)
# Stops after which no model may be called again in this run.
_HARD_STOPS: Final = frozenset({StopReason.MAX_TOKENS.value, StopReason.WALL_CLOCK.value,
                                StopReason.DAILY_SPEND_CAP.value})
# Stops that end the research (UX4, #85): the hard ones, and the Invitee
# rejecting an Approval. Unlike a hard stop, a rejection still lets the writer
# answer from what was verified.
_ENDING_STOPS: Final = _HARD_STOPS | {StopReason.APPROVAL_REJECTED.value}


@dataclass(frozen=True)
class _Called:
    """How one tool call went: waiting on an Approval, or rejected."""

    awaiting: str | None = None
    rejected: bool = False


def _list(value: object) -> list[Any]:
    return list(value) if isinstance(value, list | tuple) else []


def _int(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _map(value: object) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _retry_on(exc: Exception) -> bool:
    return isinstance(exc, _TRANSIENT) and not isinstance(exc, RunCancelled)


# --------------------------------------------------------------------------
# State
# --------------------------------------------------------------------------


class TaskState(TypedDict, total=False):
    key: str
    specialist: str
    description: str
    depends_on: list[str]
    ordinal: int
    task_id: str | None
    status: str  # pending | running | done | stopped
    iteration: int
    tool_calls: int
    rounds: list[dict[str, object]]
    # The tool calls the last model turn asked for, made in the next step.
    pending: dict[str, object] | None
    claims: list[dict[str, object]]
    summary: str


class SupervisorState(TypedDict, total=False):
    question: str
    memory: dict[str, object]
    hint: dict[str, object]
    intent: str
    understanding: dict[str, object]
    scope: dict[str, object]
    tasks: list[TaskState]
    claims: list[dict[str, object]]
    research_rounds: int
    outcome: dict[str, object]
    stop_reason: str | None
    # S8: a deferred reporting task, and what `record` / `report` did.
    report: dict[str, object]
    research_session_id: str | None
    recorded: dict[str, object]
    report_written: dict[str, object]


# --------------------------------------------------------------------------
# Structured model output
# --------------------------------------------------------------------------


class _Lenient(BaseModel):
    model_config = ConfigDict(extra="ignore")


class Understanding(_Lenient):
    intent: Intent = Intent.LOOKUP
    company_names: list[str] = Field(default_factory=list)
    fiscal_years: list[str] = Field(default_factory=list)
    basis: Literal["consolidated", "standalone"] | None = None
    clarification: str | None = None
    reason: str = ""


def _fiscal_years(values: Sequence[object]) -> list[str]:
    out: list[str] = []
    for v in values:
        if isinstance(v, str):
            period = fiscal_year_period(v.replace("FY", "").strip()) or fiscal_year_period(v)
            label = period[0] if period else (v if re.fullmatch(r"FY\d{4}", v) else None)
            if label and label not in out:
                out.append(label)
    return out[:10]


def _data_tool_message(result: object) -> str:
    """A tool result as the model sees it: bounded, inside a data block."""
    return fence_report_data(tool_message_content(result))


def _report_kind(value: object) -> ReportKind:
    try:
        return ReportKind(str(value))
    except ValueError:
        return ReportKind.FINANCIAL_ANALYSIS


# --------------------------------------------------------------------------
# The graph
# --------------------------------------------------------------------------


class SupervisorGraph:
    """The supervisor with its six specialists: Research, Verification,
    Extraction, Analytics, Comparison and Reporting."""

    name = SUPERVISOR_GRAPH

    def __init__(self, registry: ToolRegistry | None = None) -> None:
        self._registry = registry or agent_registry()
        self._writer = ReportWriter(self._registry)

    # ------------------------------------------------------------ submit-time

    def budget(self, base: Budget, params: Mapping[str, object]) -> Budget:
        return base

    def recursion_limit(self, budget: Budget) -> int:
        """Supersteps: 4 to plan, one per task iteration (each task's tool
        budget plus room to report, plus the step its last calls run in) for
        the first and the extra round, a verify after each, then answer,
        record and report -- a backstop under the budget."""
        per_round = (budget.max_tool_calls_per_task or 8) + _FINISH_ITERATIONS + 2
        return 4 + (EXTRA_RESEARCH_ROUNDS + 1) * per_round * 2 + 14

    def tasks(self, request: str) -> Sequence[tuple[str, str]]:
        return [(SUPERVISOR, "Plan, delegate, verify and answer")]

    def initial_state(self, run: AgentRunRow) -> dict[str, object]:
        params = dict(run.params)
        return {
            "question": run.request, "memory": {}, "intent": "", "understanding": {},
            "scope": {}, "tasks": [], "claims": [], "research_rounds": 0, "outcome": {},
            "stop_reason": None, "report": {}, "recorded": {}, "report_written": {},
            "research_session_id": run.research_session_id,
            "hint": {"company_id": run.company_id,
                     # UX3: the Conversation's scope, when it pinned one.
                     "company_ids": [c for c in _list(params.get("company_ids"))
                                     if isinstance(c, str)][:10],
                     "conversation_id": run.conversation_id,
                     "fiscal_years": _fiscal_years(_list(params.get("fiscal_years"))),
                     "basis": params.get("basis") if params.get("basis") in (
                         "consolidated", "standalone") else None,
                     "max_rounds": params.get("max_rounds")},
        }

    # ------------------------------------------------------------ model calls

    async def _ask_json(self, ctx: RunContext, prompt: Prompt, user: str, *,
                        operation: Operation, step: int, source: str, agent: str,
                        count_step: bool = True,
                        system: str | None = None) -> dict[str, object] | None:
        """One structured model call; one repair attempt if the reply is not
        a JSON object (its CallMeta says `attempt_of="repair"`). None when it
        still is not."""
        messages: list[dict[str, object]] = [
            {"role": "system", "content": system or prompt.text},
            {"role": "user", "content": user},
        ]
        for attempt in range(2):
            meta = prompt.meta(operation, agent=agent, task_id=ctx.task_id, step=step,
                               attempt_of=REPAIR if attempt else None, json_reply=True)
            resp = await ctx.complete(messages, [], meta=meta, source=source)
            await ctx.record_model_step(resp.usage, step=step, source=source, meta=meta,
                                        count_step=count_step and attempt == 0, agent=agent)
            body = json_object(resp.content)
            if body is not None:
                return body
            messages += [{"role": "assistant", "content": resp.content or ""},
                         {"role": "user", "content": "Reply with ONE JSON object only."}]
        log.warning("supervisor.unparseable_reply", run_id=ctx.run_id, prompt=prompt.name)
        return None

    # ------------------------------------------------------------ build

    def build(self, ctx: RunContext) -> StateGraph:  # type: ignore[type-arg]
        retry = RetryPolicy(max_attempts=ctx.budget.max_retries_per_task + 1,
                            retry_on=_retry_on)
        g: StateGraph = StateGraph(SupervisorState)  # type: ignore[type-arg]

        async def context(state: SupervisorState) -> dict[str, object]:
            return await self._context(ctx, state)

        async def understand(state: SupervisorState) -> dict[str, object]:
            stop = await ctx.guard("step")
            if stop is not None:
                return {"stop_reason": stop.value}
            user = json.dumps({"question": state["question"],
                               "conversation": state.get("memory", {}).get("messages", []),
                               "known_scope": {k: v for k, v in (state.get("hint") or {}).items()
                                               if k in ("company_id", "company_ids",
                                                        "fiscal_years", "basis") and v}},
                              ensure_ascii=False)
            body = await self._ask_json(ctx, ctx.prompt("understand"), user,
                                        operation=Operation.UNDERSTAND, step=0,
                                        source=SOURCE_SUPERVISOR, agent=SUPERVISOR)
            try:
                u = Understanding.model_validate(body or {})
            except ValidationError:
                u = Understanding()
            return {"intent": u.intent.value, "understanding": {
                "company_names": [n for n in u.company_names if isinstance(n, str)][:3],
                "fiscal_years": _fiscal_years(u.fiscal_years), "basis": u.basis,
                "clarification": u.clarification, "reason": u.reason}}

        async def scope(state: SupervisorState) -> dict[str, object]:
            return await self._scope(ctx, state)

        async def plan(state: SupervisorState) -> dict[str, object]:
            return await self._plan(ctx, state)

        async def research(state: SupervisorState) -> dict[str, object]:
            return await self._research(ctx, state)

        async def verify(state: SupervisorState) -> dict[str, object]:
            return await self._verify(ctx, state)

        async def synthesize(state: SupervisorState) -> dict[str, object]:
            return await self._synthesize(ctx, state)

        async def record(state: SupervisorState) -> dict[str, object]:
            return await self._record(ctx, state)

        async def report(state: SupervisorState) -> dict[str, object]:
            return await self._report(ctx, state)

        for name, fn in (("context", context), ("understand", understand), ("scope", scope),
                         ("plan", plan), ("research", research), ("verify", verify),
                         ("synthesize", synthesize), ("record", record),
                         ("report", report)):
            g.add_node(name, traced_node(name, fn), retry_policy=retry)
        g.add_edge(START, "context")
        g.add_edge("context", "understand")
        g.add_conditional_edges(
            "understand", lambda s: "synthesize" if s.get("stop_reason") else "scope",
            ["scope", "synthesize"])
        g.add_conditional_edges(
            "scope", lambda s: "synthesize" if s.get("outcome") or s.get("stop_reason")
            else "plan", ["plan", "synthesize"])
        g.add_edge("plan", "research")
        g.add_conditional_edges("research", self._after_research, ["research", "verify"])
        g.add_conditional_edges("verify", self._after_verify, ["research", "synthesize"])
        g.add_edge("synthesize", "record")
        g.add_conditional_edges(
            "record", lambda s: "report" if self._wants_report(s) else END, ["report", END])
        g.add_edge("report", END)
        return g

    # ------------------------------------------------------------ context

    async def _context(self, ctx: RunContext, state: SupervisorState) -> dict[str, object]:
        hint = state.get("hint") or {}
        conversation_id = hint.get("conversation_id")
        session_id = state.get("research_session_id")
        memory: dict[str, object] = {"messages": [], "verified_claims": []}
        session_claims = 0
        async with ctx.session() as s:
            if isinstance(conversation_id, str):
                rows = await ConversationRepository(s).recent_messages(
                    conversation_id, before_run=ctx.run_id, limit=40)
                memory = assemble_memory([(m.role, m.text, m.claims or []) for m in rows]).body()
            if isinstance(session_id, str):
                found = await ResearchService(s).memory(session_id)
                known = {(c.get("text"), c.get("value"), c.get("fiscal_year"))
                         for c in _list(memory.get("verified_claims")) if isinstance(c, Mapping)}
                extra = [c for c in found
                         if (c.get("text"), c.get("value"), c.get("fiscal_year")) not in known]
                memory["verified_claims"] = [*extra, *_list(memory.get("verified_claims"))]
                session_claims = len(extra)
            await s.rollback()
        tracing.set_current({"fdi.memory.messages": len(_list(memory.get("messages"))),
                             "fdi.memory.claims": len(_list(memory.get("verified_claims"))),
                             "fdi.memory.session_claims": session_claims})
        return {"memory": memory}

    # ------------------------------------------------------------ scope

    async def _scope(self, ctx: RunContext, state: SupervisorState) -> dict[str, object]:
        intent = state.get("intent") or Intent.LOOKUP.value
        u = state.get("understanding") or {}
        hint = state.get("hint") or {}
        if intent == Intent.OUT_OF_SCOPE.value:
            return {"outcome": {"kind": "refusal", "text": (
                "FDI answers questions from the filed Reports it holds; this question is "
                "not one the Reports can answer.")}}
        if intent == Intent.NEEDS_CLARIFICATION.value and u.get("clarification"):
            return {"outcome": {"kind": "clarification", "text": str(u["clarification"])}}

        pinned = [c for c in _list(hint.get("company_ids")) if isinstance(c, str)]
        companies: list[dict[str, object]] = []
        async with ctx.session() as s:
            registry = CompanyRegistry(s, ctx.deps.store)

            async def entry(company_id: str, name: str) -> dict[str, object]:
                return {"company_id": company_id, "name": name, "reports": [
                    {"doc_id": r.doc_id, "fiscal_year": r.fiscal_year,
                     "bases": list(r.bases_present), "company_id": company_id}
                    for r in await registry.company_reports(company_id)]}

            pinned_views = [v for v in [await registry.get_company(c) for c in pinned]
                            if v is not None]
            in_scope = {v.id for v in pinned_views}
            scope_names = ", ".join(v.name for v in pinned_views)
            names = [n for n in _list(u.get("company_names")) if isinstance(n, str)]
            for name in names[:3]:
                res = await registry.resolve_company(name)
                options = ([(res.company.id, res.company.name)] if res.company is not None
                           else [(c.id, c.name) for c in res.candidates])
                if pinned_views:
                    # A pinned scope is a restriction: resolve within it.
                    inside = [o for o in options if o[0] in in_scope]
                    if options and not inside:
                        return {"outcome": {"kind": "clarification", "text": (
                            f"\"{name}\" is outside this conversation's scope "
                            f"({scope_names}). Add it to the scope to ask about it.")}}
                    options = inside
                if len(options) > 1:
                    listed = ", ".join(o[1] for o in options[:5])
                    return {"outcome": {"kind": "clarification", "text": (
                        f"Which company do you mean by \"{name}\": {listed}?")}}
                if not options:
                    return {"outcome": {"kind": "refusal", "text": (
                        f"FDI holds no Reports for a company called \"{name}\".")}}
                company_id, company_name = options[0]
                if all(x["company_id"] != company_id for x in companies):
                    companies.append(await entry(company_id, company_name))
            if not companies:
                for v in pinned_views:
                    companies.append(await entry(v.id, v.name))
            if not companies and not pinned and isinstance(hint.get("company_id"), str):
                view = await registry.get_company(str(hint["company_id"]))
                if view is not None:
                    companies.append(await entry(view.id, view.name))
        years = _fiscal_years([*_list(u.get("fiscal_years")),
                               *_list(hint.get("fiscal_years"))])
        basis = u.get("basis") or hint.get("basis")
        first = companies[0] if companies else None
        resolved = {
            "company_id": first["company_id"] if first else None,
            "company_name": first["name"] if first else None,
            "company_ids": [c["company_id"] for c in companies],
            "companies": [{"company_id": c["company_id"], "name": c["name"]}
                          for c in companies],
            # Pinned by the Conversation: tools may not reach outside it.
            "restricted": bool(pinned_views),
            "pinned_ids": [v.id for v in pinned_views],
            "reports": [r for c in companies for r in _list(c["reports"])],
            "fiscal_years": years, "basis": basis,
        }
        await ctx.emit(event(EventType.SCOPE_RESOLVED,
                             company_id=first["company_id"] if first else None,
                             company_ids=[str(c["company_id"]) for c in companies],
                             fiscal_years=list(years),
                             basis=basis if isinstance(basis, str) else None,
                             reports=len(_list(resolved["reports"]))))
        tracing.set_current({"fdi.scope.companies": len(companies),
                             "fdi.scope.reports": len(_list(resolved["reports"])),
                             "fdi.scope.restricted": bool(pinned_views)})
        return {"scope": resolved}

    # ------------------------------------------------------------ plan

    async def _plan(self, ctx: RunContext, state: SupervisorState) -> dict[str, object]:
        question = state["question"]
        planned = single_task_plan(question, RESEARCH_AGENT)
        report: dict[str, object] = {}
        if state.get("intent") == Intent.INVESTIGATION.value:
            stop = await ctx.guard("step")
            if stop is None:
                max_tasks = min(ctx.budget.max_dispatches or 10, MAX_PLANNED_TASKS)
                plan_prompt = ctx.prompt("plan")
                system = (plan_prompt.text.replace("{max_tasks}", str(max_tasks))
                          .replace("{specialists}", ", ".join(SPECIALISTS)))
                body = await self._ask_json(
                    ctx, plan_prompt, json.dumps({"question": question,
                                                   "scope": _scope_line(state)},
                                                  ensure_ascii=False),
                    operation=Operation.PLAN, step=1, source=SOURCE_SUPERVISOR,
                    agent=SUPERVISOR, system=system)
                try:
                    candidate = validate_plan(plan_from_body(body), specialists=SPECIALISTS,
                                              max_tasks=max_tasks)
                    planned, report = _defer_reporting(candidate, body)
                except PlanError as exc:
                    log.info("supervisor.plan_rejected", run_id=ctx.run_id, error=str(exc))
                    planned = single_task_plan(question, RESEARCH_AGENT)
        tasks = [_task_state(t, i) for i, t in enumerate(planned)]
        specialists = sorted({t.specialist for t in planned} | ({REPORTING} if report else set()))
        # The checklist the activity block ticks off (UX4, #85): one item per
        # planned task, in plan order -- the deferred report last.
        items = [(t.key, t.specialist, t.description) for t in planned]
        if report:
            items.append((str(report["key"]), REPORTING,
                          f"Write a {str(report['kind']).replace('_', ' ')}"))
        await ctx.emit(event(EventType.PLAN_CREATED, tasks=len(tasks) + (1 if report else 0),
                             specialists=specialists,
                             task_keys=[k for k, _, _ in items],
                             task_specialists=[sp for _, sp, _ in items],
                             task_titles=[task_title(d) for _, _, d in items]))
        return {"tasks": tasks, "report": report}

    # ------------------------------------------------------------ work

    def _after_research(self, state: SupervisorState) -> str:
        if state.get("stop_reason"):
            return "verify"
        open_ = [t for t in state.get("tasks", []) if t.get("status") in ("pending", "running")]
        return "research" if open_ else "verify"

    async def _research(self, ctx: RunContext, state: SupervisorState) -> dict[str, object]:
        """One superstep of every running task: the tool calls its last model
        turn asked for, then -- for tasks newly ready, too -- its next model
        turn. A call that needs an Approval pauses the run here."""
        tasks = [dict(t) for t in state.get("tasks", [])]
        # 1. Make the calls the last model turns asked for (deterministic from
        #    the checkpoint, so a resumed step re-runs the same calls).
        acting = [t for t in tasks if t.get("status") == "running" and t.get("pending")]
        acted = await asyncio.gather(*(_in_task("act", t, self._act(ctx, state, t))
                                       for t in acting))
        awaiting = [str(a["_awaiting"]) for a in acted if a.get("_awaiting")]
        if awaiting:
            # Pause; the decision re-dispatches the run, this step runs again
            # from the top (calls already made are skipped), and each decision
            # is read from its Approval row, not from the resume value.
            interrupt({"approval_ids": awaiting})
        by_key = {str(a["key"]): a for a in acted}
        tasks = [by_key.get(str(t["key"]), t) for t in tasks]
        # A rejected Approval ends the run's work too (UX4, #85): nothing more
        # is dispatched, and the answer is written from what is verified.
        hard = next((a.get("_stop") for a in acted if a.get("_stop") in _ENDING_STOPS), None)

        # 2. Start what is ready (after the calls: a pause never re-dispatches).
        plan = [PlannedTask(key=str(t["key"]), specialist=str(t["specialist"]),
                            description=str(t["description"]),
                            depends_on=tuple(str(d) for d in _list(t.get("depends_on"))))
                for t in tasks]
        done = {str(t["key"]) for t in tasks if t.get("status") in ("done", "stopped")}
        running = {str(t["key"]) for t in tasks if t.get("status") == "running"}
        stop_reason: str | None = None
        if hard is None:
            for p in ready(plan, done=done, running=running,
                           max_parallel=ctx.budget.max_parallel_tasks):
                stop = await ctx.guard("dispatch")
                if stop is not None:
                    stop_reason = stop.value
                    break
                t = next(x for x in tasks if x["key"] == p.key)
                t["task_id"] = await ctx.add_task(specialist=p.specialist,
                                                  description=p.description,
                                                  dependencies=list(p.depends_on), key=p.key)
                t["status"] = "running"
        if stop_reason is not None or hard is not None:
            # No budget to start what is left: those tasks never ran.
            for t in tasks:
                if t.get("status") == "pending":
                    t["status"] = "stopped"

        # 3. The next model turn of every running task with no calls owed.
        thinking = [t for t in tasks if t.get("status") == "running" and not t.get("pending")]
        if hard is None:
            thought = await asyncio.gather(*(_in_task("think", t, self._think(ctx, state, t))
                                             for t in thinking))
            by_key = {str(r["key"]): r for r in thought}
            tasks = [by_key.get(str(t["key"]), t) for t in tasks]
            hard = next((r.get("_stop") for r in thought if r.get("_stop") in _HARD_STOPS),
                        None)
        for t in tasks:
            t.pop("_stop", None)
            t.pop("_awaiting", None)
        out: dict[str, object] = {"tasks": tasks}
        if hard or stop_reason:
            out["stop_reason"] = hard or stop_reason
        return out

    def _messages(self, state: SupervisorState, t: Mapping[str, object],
                  results: Mapping[tuple[int, str], AgentToolInvocationRow], *,
                  system: str) -> list[dict[str, object]]:
        memory = state.get("memory") or {}
        scope = state.get("scope") or {}
        intro = {
            "task": t["description"], "question": state["question"],
            # The turns before this one (bounded by `assemble_memory`): a
            # follow-up such as "consolidated, latest year" is only a task
            # alongside the question it answers.
            "conversation": memory.get("messages", []),
            "scope": _scope_line(state),
            "company_id": _single_company(state),
            "companies": _list(scope.get("companies")),
            "reports": scope.get("reports", []),
            "already_verified": memory.get("verified_claims", []),
        }
        messages: list[dict[str, object]] = [
            {"role": "system", "content": system},
            {"role": "user", "content": json.dumps(intro, ensure_ascii=False, default=str)},
        ]
        for rnd in _list(t.get("rounds")):
            calls = _list(_map(rnd).get("calls"))
            messages.append({"role": "assistant", "tool_calls": [
                {"id": c["id"], "type": "function",
                 "function": {"name": c["name"], "arguments": json.dumps(c["arguments"])}}
                for c in calls]})
            for c in calls:
                row = results.get((_int(_map(rnd).get("step")), str(c["id"])))
                result: object = row.result if row is not None else {
                    "error": "this tool call was not made (the task stopped first)"}
                messages.append({"role": "tool", "tool_call_id": c["id"],
                                 "content": _data_tool_message(result)})
        return messages

    def _limit(self, ctx: RunContext, state: SupervisorState) -> int:
        limit = ctx.budget.max_tool_calls_per_task or 8
        hint = state.get("hint") or {}
        if isinstance(hint.get("max_rounds"), int):
            limit = min(limit, _int(hint["max_rounds"]))
        return limit

    async def _think(self, ctx: RunContext, state: SupervisorState,
                     task: dict[str, object]) -> dict[str, object]:
        """One model turn of one task: the tool calls it asks for (made in
        the next step) -- or its findings, which end the task."""
        t = dict(task)
        specialist = str(t.get("specialist") or RESEARCH)
        iteration = _int(t.get("iteration"))
        tool_calls = _int(t.get("tool_calls"))
        stop = await ctx.guard("tool", task_tool_calls=tool_calls)
        if stop is not None and stop.value in _HARD_STOPS:
            await ctx.finish_task(str(t["task_id"]), TaskStatus.CANCELLED,
                                  error=f"stopped: {stop.value}")
            return t | {"status": "stopped", "_stop": stop.value}
        finishing = stop is not None or iteration >= self._limit(ctx, state) + \
            _FINISH_ITERATIONS - 1
        invocations = {(r.step, r.tool_call_id): r for r in await ctx.invocations()}
        prompt = _specialist_prompt(ctx, specialist)
        messages = self._messages(state, t, invocations, system=prompt.text)
        if finishing:
            messages.append({"role": "user", "content": (
                "Your tool budget for this task is spent. Reply now with your findings "
                "JSON, citing only Evidence you already have.")})
        schemas = [] if finishing else self._registry.schemas_for(specialist)
        # A task's first turn must call a tool: offered tools on "auto",
        # GPT-4.1 wrote research findings from its own knowledge and called
        # nothing, so every claim lacked Evidence and none was verified. After
        # the first round it may answer once it has looked.
        require = bool(schemas) and iteration == 0
        source = SOURCES.get(specialist, SOURCE_RESEARCH)
        # What this turn's context holds (O2, spec §5.3), on its
        # `agent.specialist` span.
        tracing.set_current({
            "fdi.context.rounds": len(_list(t.get("rounds"))),
            "fdi.context.chars": len(json.dumps(messages, ensure_ascii=False, default=str)),
            "fdi.context.memory_claims": len(_list(
                (state.get("memory") or {}).get("verified_claims")))})
        # Findings come back as one JSON object; prose there is dropped.
        meta = prompt.meta(
            SPECIALIST_TURNS.get(specialist, Operation.RESEARCH_TURN), agent=specialist,
            task_id=str(t["task_id"]), step=iteration, json_reply=True)
        resp = await ctx.complete(messages, schemas, meta=meta, source=source,
                                  require_tool=require)
        await ctx.record_model_step(resp.usage, step=iteration, source=source, meta=meta,
                                    count_step=False, agent=specialist)
        if resp.tool_calls and not finishing:
            step_key = _int(t.get("ordinal")) * 1000 + iteration
            calls = [{"id": c.id, "name": c.name, "arguments": dict(c.arguments)}
                     for c in resp.tool_calls]
            return t | {"pending": {"step": step_key, "calls": calls},
                        "iteration": iteration + 1}
        body = json_object(resp.content)
        claims: list[dict[str, object]] = []
        raw = body.get("claims") if body else None
        if isinstance(raw, list):
            for i, c in enumerate(raw):
                claim = claim_from_body(c) if isinstance(c, Mapping) else None
                if claim is not None:
                    claims.append(claim_body(_scoped(claim, state, f"{t['key']}.{i + 1}",
                                                     str(t["key"]))))
        status = TaskStatus.COMPLETED
        if specialist == EXTRACTION and await self._left_for_review(ctx, str(t["task_id"])):
            status = TaskStatus.NEEDS_REVIEW
        # O5 (#106): a task the budget forced to finish was cut short, even
        # when it ends `completed`; findings that were not one JSON object
        # were dropped. Both are kept on the task for the run's quality
        # scores, and `truncated` goes on `task.completed`.
        await ctx.finish_task(str(t["task_id"]), status, truncated=finishing)
        summary = str(body.get("summary") or "") if body else (resp.content or "")[:500]
        return t | {"status": "done", "claims": claims, "summary": summary,
                    "iteration": iteration + 1, "pending": None, "truncated": finishing,
                    "json_dropped": body is None}

    async def _left_for_review(self, ctx: RunContext, task_id: str) -> bool:
        """Did this Extraction task leave values flagged for the Invitee's
        review (design §4.3: doubtful values go to review, not into results)?"""
        for r in await ctx.invocations():
            if r.task_id == task_id and r.tool in ("run_extraction", "get_extracted_values") \
                    and isinstance(r.result, Mapping) and _list(r.result.get("needs_review")):
                return True
        return False

    async def _act(self, ctx: RunContext, state: SupervisorState,
                   task: dict[str, object]) -> dict[str, object]:
        """Make the calls the task's last model turn asked for. Returns the
        task with them recorded -- or, at a call that needs an Approval still
        pending, marked `_awaiting` (the calls before it are made and kept)."""
        t = dict(task)
        pending = _map(t.get("pending"))
        step_key = _int(pending.get("step"))
        calls = [_map(c) for c in _list(pending.get("calls"))]
        tool_calls = _int(t.get("tool_calls"))
        invocations = {(r.step, r.tool_call_id): r for r in await ctx.invocations()}
        made = 0
        stopped: str | None = None
        for ordinal, call in enumerate(calls):
            if (step_key, str(call["id"])) in invocations:
                made += 1
                continue
            stop = await ctx.guard("tool", task_tool_calls=tool_calls + made)
            if stop is not None:
                stopped = stop.value
                break
            called = await self._call_tool(ctx, state, t, step_key, ordinal, call)
            if called.awaiting is not None:
                return t | {"_awaiting": called.awaiting}
            made += 1
            if called.rejected:
                stopped = StopReason.APPROVAL_REJECTED.value
                break
        rounds = [*_list(t.get("rounds")), {"step": step_key, "calls": calls[:made]}]
        out = t | {"rounds": rounds, "tool_calls": tool_calls + made, "pending": None}
        if stopped in _ENDING_STOPS:
            await ctx.finish_task(str(t["task_id"]), TaskStatus.CANCELLED,
                                  error=f"stopped: {stopped}")
            out |= {"status": "stopped", "_stop": stopped}
        return out

    def _env(self, ctx: RunContext, state: SupervisorState, s: Any, step: int,
             call_id: str) -> ToolEnv:
        scope = state.get("scope") or {}
        session_id = state.get("research_session_id")
        # Several Companies and none named: a search defaults to their Reports.
        doc_ids: tuple[str, ...] = ()
        if len(_list(scope.get("company_ids"))) > 1:
            doc_ids = tuple(str(r["doc_id"]) for r in _list(scope.get("reports"))
                            if isinstance(r, Mapping) and r.get("doc_id"))
        return ToolEnv(
            session=s, store=ctx.deps.store, embedder=ctx.deps.embedder,
            vector_store=ctx.deps.vector_store,
            company_id=_single_company(state), scope_doc_ids=doc_ids,
            user_id=ctx.user_id, run_id=ctx.run_id, write_key=f"{step}:{call_id}",
            research_session_id=session_id if isinstance(session_id, str) else None,
            session_factory=ctx.deps.session_factory, extractor=ctx.deps.extractor,
            extraction_approval_cells=ctx.deps.extraction_approval_cells,
            pinned=ctx.pinned, eval_run=ctx.eval_run)

    async def _call_tool(self, ctx: RunContext, state: SupervisorState,
                         t: Mapping[str, object], step: int, ordinal: int,
                         call: Mapping[str, object]) -> _Called:
        """Make one tool call and record it. Says whether the call waits on
        the Invitee (its Approval id; nothing was made) or was rejected."""
        name = str(call["name"])
        specialist = str(t.get("specialist") or RESEARCH)
        arguments = call["arguments"] if isinstance(call["arguments"], Mapping) else {}
        key = f"{step}:{call['id']}"
        # What the activity row shows (UX4, #85): bounded, never the prose.
        shown = {"call_id": str(call["id"]), "task_id": str(t["task_id"]),
                 "args": tool_argument_summary(arguments)}
        async with ctx.session() as s:
            outside = await _outside_scope(s, state, arguments)
            gate = None if outside else await self._registry.gate(
                specialist, name, arguments, self._env(ctx, state, s, step, str(call["id"])))
            await s.rollback()
        if outside is not None:
            # The Conversation pinned its Companies: nothing outside is read.
            _unmade_tool_span(name, specialist, outside_scope=True, error_kind="outside_scope")
            await ctx.record_tool_call(AgentToolInvocationRow(
                id=str(uuid.uuid4()), run_id=ctx.run_id, task_id=str(t["task_id"]),
                step=step, ordinal=ordinal, tool_call_id=str(call["id"]), tool=name,
                write_class=WriteClass.READ_ONLY.value, arguments=dict(arguments),
                status="failed", result={"error": outside}, error="outside_scope",
                evidence_count=0, duration_ms=0,
            ), event(EventType.TOOL_COMPLETED, tool=name, step=step, ok=False,
                     agent=specialist, duration_ms=0, evidence=0,
                     preview=tool_result_preview({"error": outside}), **shown))
            return _Called()
        approved = False
        if gate is not None:
            approval = await ctx.approval(tool_call_key=key, action=gate.action,
                                          arguments=gate.summary, reason=gate.reason,
                                          impact=gate.impact, tool=name, agent=specialist,
                                          call_id=str(call["id"]), task_id=str(t["task_id"]))
            if approval.status == ApprovalStatus.PENDING.value:
                _unmade_tool_span(name, specialist, approval="pending")
                return _Called(awaiting=approval.id)
            if approval.status == ApprovalStatus.WITHDRAWN.value:
                raise RunCancelled(ctx.run_id)
            if approval.status != ApprovalStatus.APPROVED.value:
                _unmade_tool_span(name, specialist, approval="rejected",
                                  error_kind="approval_rejected")
                await ctx.record_tool_call(AgentToolInvocationRow(
                    id=str(uuid.uuid4()), run_id=ctx.run_id, task_id=str(t["task_id"]),
                    step=step, ordinal=ordinal, tool_call_id=str(call["id"]), tool=name,
                    write_class=gate.write_class.value, arguments=dict(arguments),
                    status="rejected",
                    result={"error": "the Invitee rejected this action; do not retry it"},
                    error="approval_rejected", evidence_count=0, duration_ms=0,
                ), event(EventType.TOOL_COMPLETED, tool=name, step=step, ok=False,
                         rejected=True, agent=specialist, duration_ms=0, evidence=0,
                         preview="not run: you rejected it", **shown))
                return _Called(rejected=True)
            approved = True
        await ctx.emit(event(EventType.TOOL_STARTED, tool=name, step=step, agent=specialist,
                             **shown))
        started = asyncio.get_running_loop().time()
        async with ctx.session() as s:
            env = self._env(ctx, state, s, step, str(call["id"]))
            outcome = await self._registry.call(specialist, name, arguments, env,
                                                approved=approved)
            if outcome.write_class is not WriteClass.READ_ONLY and outcome.error is None:
                await s.commit()
            else:
                await s.rollback()
        duration_ms = int((asyncio.get_running_loop().time() - started) * 1000)
        evidence = len(outcome.evidence_ids)
        events = [event(EventType.TOOL_COMPLETED, tool=name, step=step,
                        ok=outcome.error is None, duration_ms=duration_ms, evidence=evidence,
                        agent=specialist, preview=tool_result_preview(outcome.result),
                        **shown)]
        if evidence:
            events.append(event(EventType.EVIDENCE_FOUND, tool=name, count=evidence))
        if name == "run_extraction" and outcome.error is None:
            plan = _map(outcome.result.get("plan"))
            events.append(event(EventType.EXTRACTION_PLANNED,
                                extraction_run_id=outcome.result.get("extraction_run_id"),
                                to_extract=_int(plan.get("to_extract")),
                                reused=_int(plan.get("to_reuse")),
                                needs_review=len(_list(outcome.result.get("needs_review")))))
        await ctx.record_tool_call(AgentToolInvocationRow(
            id=str(uuid.uuid4()), run_id=ctx.run_id, task_id=str(t["task_id"]), step=step,
            ordinal=ordinal, tool_call_id=str(call["id"]), tool=name,
            write_class=(gate.write_class if gate is not None else outcome.write_class).value,
            arguments=outcome.arguments if outcome.arguments is not None else dict(arguments),
            status="failed" if outcome.error else "completed", result=outcome.result,
            error=outcome.error, evidence_count=evidence, duration_ms=duration_ms,
        ), *events)
        return _Called()

    # ------------------------------------------------------------ verify

    def _after_verify(self, state: SupervisorState) -> str:
        open_ = [t for t in state.get("tasks", []) if t.get("status") in ("pending", "running")]
        return "research" if open_ else "synthesize"

    async def _verify(self, ctx: RunContext, state: SupervisorState) -> dict[str, object]:
        known = {str(c["claim_id"]): c for c in state.get("claims") or []}
        for t in state.get("tasks", []):
            for c in t.get("claims") or []:
                known.setdefault(str(c["claim_id"]), c)
        claims = [c for c in (claim_from_body(b) for b in known.values()) if c is not None]
        pending = [c for c in claims if c.status is ClaimStatus.PENDING]
        if pending:
            task_id = await ctx.add_task(specialist=VERIFICATION,
                                         description=f"Verify {len(pending)} claim(s)")
            checked = await self._check(ctx, state, pending)
            by_id = {c.claim_id: c for c in checked}
            claims = [by_id.get(c.claim_id, c) for c in claims]
            summary = VerificationSummary.of(checked)
            await ctx.emit(event(EventType.CLAIMS_VERIFIED, verified=len(summary.verified),
                                 not_verified=len(summary.not_verified)))
            await ctx.finish_task(task_id, TaskStatus.COMPLETED)
        out: dict[str, object] = {"claims": [claim_body(c) for c in claims]}
        # Sufficiency: one more research round for key figures that failed,
        # or when research found nothing -- within budget, never twice. A run
        # that only writes a report from its session researches nothing.
        stopped = bool(state.get("stop_reason"))
        rounds = int(state.get("research_rounds") or 0)
        failed = [c for c in claims if c.kind is ClaimKind.FIGURE
                  and c.status is not ClaimStatus.VERIFIED]
        planned = bool(state.get("tasks"))
        if planned and not stopped and rounds < EXTRA_RESEARCH_ROUNDS and (failed or not claims):
            stop = await ctx.guard("dispatch")
            if stop is None:
                detail = "; ".join(f"\"{c.text}\" ({c.reason or c.status.value})"
                                   for c in failed[:5])
                description = (
                    f"Find Evidence that establishes these figures correctly: {detail}"
                    if failed else f"Find Evidence that answers: {state['question']}")
                tasks = list(state.get("tasks", []))
                tasks.append(_task_state(PlannedTask(
                    key=f"r{rounds + 1}", specialist=RESEARCH_AGENT,
                    description=description[:1000]), len(tasks)))
                out |= {"tasks": tasks, "research_rounds": rounds + 1}
        return out

    async def _check(self, ctx: RunContext, state: SupervisorState,
                     pending: Sequence[Claim]) -> list[Claim]:
        async with ctx.session() as s:
            retrieval = RetrievalService(session=s, store=ctx.deps.store,
                                         embedder=ctx.deps.embedder,
                                         vector_store=ctx.deps.vector_store)
            facts = FinancialFactService(session=s, store=ctx.deps.store)
            checked = await verify_figures(retrieval, facts, pending)
            qualitative = [c for c in checked if c.kind is ClaimKind.QUALITATIVE]
            views = await evidence_views(retrieval, sorted(
                {i for c in qualitative for i in c.evidence_ids}))
            await s.rollback()
        if not qualitative:
            return checked
        verdicts: dict[str, tuple[QualitativeVerdict, str]] = {}
        stop = await ctx.guard("step")
        if stop is None:
            payload = [{"claim_id": c.claim_id, "claim": c.text,
                        "evidence": [{"evidence_id": i, "text": views[i].content[:3_000]}
                                     for i in c.evidence_ids if i in views and views[i].exists]}
                       for c in qualitative]
            body = await self._ask_json(ctx, ctx.prompt("verify_qualitative"), as_data(payload),
                                        operation=Operation.VERIFY_QUALITATIVE, step=2,
                                        source=SOURCE_VERIFICATION, agent=VERIFICATION)
            for v in _list(_map(body).get("verdicts")):
                if isinstance(v, Mapping):
                    try:
                        verdicts[str(v.get("claim_id"))] = (
                            QualitativeVerdict(str(v.get("verdict"))),
                            str(v.get("rationale") or "")[:300])
                    except ValueError:
                        continue
        out: list[Claim] = []
        for c in checked:
            if c.kind is ClaimKind.QUALITATIVE:
                verdict, why = verdicts.get(c.claim_id, (None, ""))
                cited = [views[i] for i in c.evidence_ids if i in views]
                out.append(verify_qualitative(c, cited, verdict, why))
            else:
                out.append(c)
        return out

    # ------------------------------------------------------------ synthesize

    async def _synthesize(self, ctx: RunContext, state: SupervisorState) -> dict[str, object]:
        preset = state.get("outcome") or {}
        if preset.get("kind") in ("clarification", "refusal"):
            await self._stream_answer(ctx, state, str(preset["kind"]),
                                      str(preset.get("text") or ""))
            return {"outcome": {**preset, "claims": [], "not_verified": [], "citations": [],
                                "policy_replaced": False}}
        claims = [c for c in (claim_from_body(b) for b in state.get("claims") or [])
                  if c is not None]
        verified = [c for c in claims if c.status is ClaimStatus.VERIFIED]
        lead = _scope_line(state)
        text: str | None = None
        stop_reason = state.get("stop_reason")
        if verified and stop_reason not in _HARD_STOPS:
            stop = await ctx.guard("step")
            if stop is None:
                numbered = [{"n": i, "claim": c.text, "value": c.value, "unit": c.unit,
                             "fiscal_year": c.fiscal_year, "basis": c.basis}
                            for i, c in enumerate(verified, 1)]
                synthesize = ctx.prompt("synthesize")
                meta = synthesize.meta(Operation.SYNTHESIZE, agent=SUPERVISOR,
                                       task_id=ctx.task_id, step=3)
                resp = await ctx.complete([
                    {"role": "system", "content": synthesize.text},
                    {"role": "user", "content": json.dumps(
                        {"question": state["question"], "scope": lead}, ensure_ascii=False)
                     + "\n" + as_data({"verified_claims": numbered})},
                ], [], meta=meta, source=SOURCE_SUPERVISOR)
                await ctx.record_model_step(resp.usage, step=3, source=SOURCE_SUPERVISOR,
                                            meta=meta, agent=SUPERVISOR)
                text = resp.content or ""
            else:
                stop_reason = stop_reason or stop.value
        # The guardrail's verdict on the model's prose (O2): one
        # `answer.policy` span.
        with tracing.span("answer.policy") as policy_span:
            offending = 0
            if text is None:
                policy_text, replaced = render_answer(verified, lead=lead), False
            else:
                # Figures the Invitee wrote, and those in the scope line (a
                # Company name may carry digits), are not claims FDI makes.
                outcome = enforce(text, verified, lead=lead,
                                  allowed=[*figures_in(state["question"]), *figures_in(lead)])
                policy_text, replaced = outcome.text, outcome.replaced
                offending = len(outcome.offending)
                if replaced:
                    log.warning("supervisor.answer_policy_replaced", run_id=ctx.run_id,
                                offending=list(outcome.offending))
            tracing.set_attributes(policy_span, {
                "fdi.policy.replaced": replaced, "fdi.policy.offending": offending,
                "fdi.answer.kind": "answer" if text is not None else "rendered"})
        async with ctx.session() as s:
            retrieval = RetrievalService(session=s, store=ctx.deps.store)
            citations = await citations_for(retrieval, verified)
            await s.rollback()
        # Only now -- the policy has passed the text -- may any of it reach
        # the Invitee (ADR-0012, ADR-0019).
        await self._stream_answer(ctx, state, "answer", policy_text)
        return {"outcome": {
            "kind": "answer", "text": policy_text, "policy_replaced": replaced,
            "claims": [claim_body(c) for c in claims],
            "not_verified": not_verified_section(claims), "citations": citations,
        }, "stop_reason": stop_reason}

    async def _stream_answer(self, ctx: RunContext, state: SupervisorState, kind: str,
                             text: str) -> None:
        """The answer, as it will be stored, in bounded `answer.delta` events
        for a run in a Conversation (UX3, ADR-0019). One `answer_id` per
        attempt: a retried or resumed step streams again under a new id, and
        the client keeps only the latest; `answer.completed` (written with the
        message) replaces them all."""
        if not isinstance((state.get("hint") or {}).get("conversation_id"), str):
            return
        pieces = answer_chunks(text)
        if not pieces:
            return
        answer_id = str(uuid.uuid4())
        await ctx.emit(*(event(EventType.ANSWER_DELTA, answer_id=answer_id, index=i,
                               count=len(pieces), kind=kind, text=piece)
                         for i, piece in enumerate(pieces)))

    # ------------------------------------------------------------ record

    def _wants_report(self, state: SupervisorState) -> bool:
        return bool(state.get("report")) and bool(state.get("research_session_id")) \
            and state.get("stop_reason") not in _HARD_STOPS

    async def _record(self, ctx: RunContext, state: SupervisorState) -> dict[str, object]:
        """Save the run's Findings, Evidence snapshots and results into its
        Research session (one is created when a report was asked for and the
        run has none). Idempotent: every row is keyed. An eval run records
        nothing (registry R4: it is read-only), so it never writes a report."""
        if ctx.eval_run:
            return {}
        outcome = state.get("outcome") or {}
        session_id = state.get("research_session_id")
        wanted = bool(state.get("report")) and outcome.get("kind") == "answer"
        if not isinstance(session_id, str) and not wanted:
            return {}
        claims = [c for c in (claim_from_body(b) for b in _list(outcome.get("claims")))
                  if c is not None]
        tasks = [TaskOutput(key=str(t.get("key")), specialist=str(t.get("specialist")),
                            description=str(t.get("description") or ""),
                            summary=str(t.get("summary") or ""))
                 for t in state.get("tasks", [])]
        findings = assemble_findings(ctx.run_id, tasks, claims)
        async with ctx.session() as s:
            if not isinstance(session_id, str):
                session_id = await self._session_for_report(ctx, state, s)
            retrieval = RetrievalService(session=s, store=ctx.deps.store)
            recorded = await ResearchService(s).record_run(
                session_id, ctx.run_id, findings,
                await AgentRunRepository(s).invocations(ctx.run_id), retrieval)
            await s.commit()
        await ctx.emit(event(EventType.FINDINGS_SAVED, research_session_id=session_id,
                             findings=recorded.findings, snapshots=recorded.snapshots,
                             analytics=recorded.analytics, comparisons=recorded.comparisons))
        return {"research_session_id": session_id, "recorded": {
            "findings": len(findings), "new_findings": recorded.findings,
            "analytics": recorded.analytics, "comparisons": recorded.comparisons}}

    async def _session_for_report(self, ctx: RunContext, state: SupervisorState,
                                  s: Any) -> str:
        """The run's own session, created for the report it was asked for:
        about the run's Company, attached to its Conversation when that is
        not saved yet. Keyed by the run, so a resumed step finds it."""
        repo = ResearchRepository(s)
        made = await repo.write_for(ctx.run_id, "research_session")
        if made is not None:
            return made.target_id
        scope = state.get("scope") or {}
        hint = state.get("hint") or {}
        conversation_id = hint.get("conversation_id")
        if isinstance(conversation_id, str) and await repo.for_conversation(conversation_id):
            conversation_id = None
        title = " ".join(state["question"].split())[:200] or "Research"
        company = scope.get("company_id")
        row = await repo.create(user_id=ctx.user_id, title=title,
                                company_id=company if isinstance(company, str) else None,
                                conversation_id=conversation_id
                                if isinstance(conversation_id, str) else None)
        await repo.record_write(run_id=ctx.run_id, write_key="research_session",
                                kind="research_session", target_id=row.id)
        run = await AgentRunRepository(s).get(ctx.run_id)
        if run is not None:
            run.research_session_id = row.id
        return row.id

    # ------------------------------------------------------------ report

    async def _report(self, ctx: RunContext, state: SupervisorState) -> dict[str, object]:
        if ctx.eval_run:
            return {}  # unreachable: `_record` gave it no session; never write one
        request = state.get("report") or {}
        session_id = state.get("research_session_id")
        assert isinstance(session_id, str)
        kind = _report_kind(request.get("kind"))
        instructions = str(request.get("instructions") or "")
        async with ctx.session() as s:
            repo = ResearchRepository(s)
            report = await repo.report_for_run(ctx.run_id)
            if report is None:
                research = await repo.get(session_id)
                report = await repo.create_report(
                    session_id=session_id, user_id=ctx.user_id, kind=kind.value,
                    title=f"{kind.value.replace('_', ' ').capitalize()}: "
                          f"{research.title if research else 'Research'}"[:200],
                    instructions=instructions)
                await repo.attach_run(report.id, ctx.run_id)
            tasks = await AgentRunRepository(s).tasks(ctx.run_id)
            await s.commit()
        task = next((t for t in tasks if t.specialist == REPORTING), None)
        task_id = task.id if task is not None else await ctx.add_task(
            specialist=REPORTING, description=f"Write a {kind.value.replace('_', ' ')}",
            key=str(request["key"]) if request.get("key") else None)
        written = await self._writer.write(ctx, session_id=session_id, task_id=task_id,
                                           step_base=_REPORT_STEP, instructions=instructions)
        await ctx.finish_task(task_id, TaskStatus.COMPLETED)
        await ctx.emit(event(EventType.REPORT_SAVED, report_id=written.report_id,
                             fallback=written.fallback))
        return {"report_written": {"report_id": written.report_id, "fallback": written.fallback}}

    # ------------------------------------------------------------ outcome

    async def outcome(self, ctx: RunContext, final: Mapping[str, object]) -> RunOutcome:
        o = final.get("outcome") if isinstance(final.get("outcome"), Mapping) else {}
        assert isinstance(o, Mapping)
        kind = str(o.get("kind") or "answer")
        text = str(o.get("text") or "")
        claims = _list(o.get("claims"))
        not_verified = _list(o.get("not_verified"))
        citations = _list(o.get("citations"))
        scope = _map(final.get("scope"))
        scope.pop("reports", None)
        stop = final.get("stop_reason")
        stop_reason = StopReason(stop) if isinstance(stop, str) else None
        task_flags = {str(t["task_id"]): {"truncated": bool(t.get("truncated")),
                                          "json_dropped": bool(t.get("json_dropped"))}
                      for t in _list(final.get("tasks"))
                      if isinstance(t, Mapping) and t.get("task_id")}
        if stop_reason is None and any(f["truncated"] for f in task_flags.values()):
            # O5 (#106): research the per-task tool budget cut short is not a
            # complete answer, whatever the writer made of it.
            stop_reason = StopReason.MAX_TOOL_CALLS
        status = RunStatus.COMPLETED_PARTIAL if stop_reason else RunStatus.COMPLETED
        trace = [{"round": r.step, "tool": r.tool, "arguments": dict(r.arguments),
                  "result": r.result, "error": r.error} for r in await ctx.invocations()]
        recorded = _map(final.get("recorded"))
        written = _map(final.get("report_written"))
        result = {"kind": kind, "answer": text, "intent": final.get("intent"), "scope": scope,
                  "claims": claims, "not_verified": not_verified, "citations": citations,
                  "policy_replaced": bool(o.get("policy_replaced")),
                  "research_session_id": final.get("research_session_id"),
                  "findings_saved": _int(recorded.get("findings")),
                  "research_report_id": written.get("report_id")}
        job_result = {"answer": text,
                      "citations": [ask_citation(c) for c in citations if isinstance(c, Mapping)],
                      "tool_trace": trace, "kind": kind, "scope": scope,
                      "claims": claims, "not_verified": not_verified}
        return RunOutcome(
            status=status, result=result, stop_reason=stop_reason, job_result=job_result,
            citations=len(citations),
            reply=ConversationReply(kind=kind, text=text, claims=claims,
                                    not_verified=not_verified, citations=citations,
                                    scope=scope),
            versions={**ctx.pinned.as_record(), "graph": SUPERVISOR_GRAPH},
            task_flags=task_flags,
        )


def _specialist_prompt(ctx: RunContext, specialist: str) -> Prompt:
    """The run's pinned prompt for a tool-using specialist; an unknown one
    runs as research."""
    return ctx.prompt(AGENT_PROMPTS.get(specialist, AGENT_PROMPTS[RESEARCH]))


def _defer_reporting(planned: Sequence[PlannedTask], body: Mapping[str, object] | None
                     ) -> tuple[list[PlannedTask], dict[str, object]]:
    """The plan without its reporting task (at most one; it runs after
    `record`, from the saved Findings), and that task's request. Dependencies
    on it are dropped: nothing may wait on the report."""
    raw = {str(t.get("key")): t for t in _list(_map(body).get("tasks")) if isinstance(t, Mapping)}
    report: dict[str, object] = {}
    kept: list[PlannedTask] = []
    reporting = {t.key for t in planned if t.specialist == REPORTING}
    for t in planned:
        if t.specialist == REPORTING:
            if not report:
                report = {"key": t.key, "instructions": t.description,
                          "kind": _report_kind(_map(raw.get(t.key)).get("report_kind")).value}
            continue
        kept.append(replace(t, depends_on=tuple(d for d in t.depends_on if d not in reporting)))
    return kept, report


def _unmade_tool_span(name: str, specialist: str, *, outside_scope: bool = False,
                      approval: str = "none", error_kind: str | None = None) -> None:
    """An `agent.tool` span for a call the supervisor did not make -- outside
    the pinned scope, or held for (or refused by) the Invitee's Approval --
    so the trace shows every call the model asked for (O2)."""
    with tracing.span("agent.tool", {
            "fdi.tool": name, "fdi.specialist": specialist, "fdi.outside_scope": outside_scope,
            "fdi.approval": approval, "fdi.tool.ok": False if error_kind else None,
            "fdi.tool.error_kind": error_kind, "fdi.evidence_count": 0}):
        pass


async def _in_task(operation: str, t: Mapping[str, object],
                   work: Awaitable[dict[str, object]]) -> dict[str, object]:
    """One specialist's turn in its own `agent.specialist` span, with its
    Agent task bound for every span and log line under it (S10)."""
    task_id = t.get("task_id")
    with tracing.bind(task_id=str(task_id) if task_id else None), tracing.span(
            "agent.specialist", {"fdi.specialist": str(t.get("specialist") or ""),
                                 "fdi.operation": operation}):
        return await work


def _task_state(t: PlannedTask, ordinal: int) -> TaskState:
    return {"key": t.key, "specialist": t.specialist, "description": t.description,
            "depends_on": list(t.depends_on), "ordinal": ordinal + 1, "task_id": None,
            "status": "pending", "iteration": 0, "tool_calls": 0, "rounds": [],
            "pending": None, "claims": [], "summary": ""}


def _single_company(state: SupervisorState) -> str | None:
    """The run's Company when its scope holds exactly one (a tool's default)."""
    scope = state.get("scope") or {}
    ids = [c for c in _list(scope.get("company_ids")) if isinstance(c, str)]
    company = scope.get("company_id")
    if len(ids) > 1:
        return None
    return company if isinstance(company, str) else None


def _report_companies(state: SupervisorState) -> dict[str, str]:
    """doc_id -> company_id over the scope's Reports."""
    return {str(r["doc_id"]): str(r["company_id"])
            for r in _list((state.get("scope") or {}).get("reports"))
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


async def _outside_scope(s: Any, state: SupervisorState,
                         arguments: Mapping[str, object]) -> str | None:
    """Why a call reaches outside the Conversation's pinned Companies (UX3,
    ADR-0019), or None when it does not (or nothing is pinned)."""
    scope = state.get("scope") or {}
    if not scope.get("restricted"):
        return None
    allowed = {c for c in _list(scope.get("pinned_ids")) if isinstance(c, str)}
    names = ", ".join(str(_map(c).get("name")) for c in _list(scope.get("companies")))
    refusal = (f"outside this conversation's scope ({names}); use only its Companies' "
               "Reports")
    if any(c not in allowed for c in _named(arguments, _COMPANY_KEYS)):
        return refusal
    by_doc = _report_companies(state)
    docs = set(_named(arguments, _DOC_KEYS))
    docs |= {e.split(":", 1)[0] for e in _named(arguments, _EVIDENCE_KEYS) if ":" in e}
    for doc_id in docs - set(by_doc):
        document = await s.get(Document, doc_id)
        if document is None or document.company_id not in allowed:
            return refusal
    return None


def _scoped(claim: Claim, state: SupervisorState, claim_id: str, task_key: str) -> Claim:
    """A proposed Claim completed from the run's scope: its Company (the
    scope's one Company, or the one its Evidence's Reports belong to), and the
    basis when the scope fixed one and the Claim named none."""
    scope = state.get("scope") or {}
    basis = scope.get("basis")
    return replace(
        claim, claim_id=claim_id, task_id=task_key, status=ClaimStatus.PENDING, checks=(),
        company_id=claim.company_id or _single_company(state)
        or _evidence_company(claim, state),
        basis=claim.basis or (basis if isinstance(basis, str) else None),
    )


def _scope_line(state: SupervisorState) -> str:
    scope = state.get("scope") or {}
    name = scope.get("company_name")
    names = [str(_map(c).get("name")) for c in _list(scope.get("companies"))
             if _map(c).get("name")]
    years = scope.get("fiscal_years") or []
    reports = scope.get("reports") or []
    basis = scope.get("basis")
    if not name and not names:
        return "Scope: all Reports FDI holds."
    covered = _list(years) or sorted({str(r.get("fiscal_year")) for r in _list(reports)
                                      if isinstance(r, Mapping) and r.get("fiscal_year")},
                                     reverse=True)
    parts = [f"Companies: {', '.join(names)}" if len(names) > 1 else f"Company: {name}"]
    if covered:
        parts.append(f"Fiscal years: {', '.join(str(y) for y in covered)}")
    parts.append(f"Basis: {basis}" if basis else "Basis: as each figure states")
    return "Scope -- " + "; ".join(parts) + "."
