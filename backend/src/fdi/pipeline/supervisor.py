"""The supervisor graph: plan, delegate, verify, answer (S7, design §4.1,
ADR-0011 / ADR-0012).

    context -> understand -> scope -> plan -> research* -> verify -> synthesize
                    |           |                  ^           |
                    +-----------+-> (clarify | refuse)         +-- one more research
                                                                   round if key figures
                                                                   did not verify

* `understand` (one model call) classifies the request -- lookup,
  investigation, out of scope, needs clarification -- and names the Company,
  Fiscal years and basis it is about.
* `scope` resolves those names through the Company registry (S2): an
  ambiguous Company becomes a clarifying question, never a guess.
* `plan` is one Research task for a lookup; for an investigation the model
  proposes Agent tasks with dependencies, which `fdi.core.agent_plan` validates
  (registered specialists only, no cycle, within the dispatch budget).
* `research` runs one iteration of every ready Research task (at most
  `max_parallel_tasks` at once) per step: one model call each, then that
  call's tool calls through the tool registry. A task ends with findings as
  Claims, each tied to Evidence ids, or at its tool budget.
* `verify` checks every new Claim: figures deterministically (lookup against
  Evidence, Financial facts and recomputed Metrics), qualitative Claims by a
  model judging the cited Evidence text only. Key figures that fail get ONE
  more research round when the budget allows.
* `synthesize` writes the answer from verified Claims only, and the answer
  policy (`fdi.core.answer_policy`) rejects any unverified figure in it.

State holds the plan, each task's tool calls (not their results -- those are
on `agent_tool_invocation`) and the Claims; Report content never enters it.
"""

import asyncio
import json
import re
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any, Final, Literal, TypedDict

import openai
import structlog
from langgraph.graph import END, START, StateGraph
from langgraph.types import RetryPolicy
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from fdi.core.agent import tool_message_content
from fdi.core.agent_plan import (
    Intent,
    PlanError,
    PlannedTask,
    assemble_memory,
    plan_from_body,
    ready,
    single_task_plan,
    validate_plan,
)
from fdi.core.agent_runtime import (
    Budget,
    EventType,
    RunStatus,
    StopReason,
    TaskStatus,
    event,
)
from fdi.core.answer_policy import enforce, not_verified_section, render_answer
from fdi.core.claims import (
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
from fdi.core.issuer import fiscal_year_period
from fdi.pipeline.agent_prompts import (
    PLAN,
    RESEARCH,
    SYNTHESIZE,
    UNDERSTAND,
    VERIFY,
    Prompt,
    as_data,
    versions,
)
from fdi.pipeline.agent_runs import ConversationReply, RunCancelled, RunContext, RunOutcome
from fdi.pipeline.agent_tool_registry import (
    RESEARCH as RESEARCH_AGENT,
)
from fdi.pipeline.agent_tool_registry import (
    VERIFICATION,
    ToolEnv,
    ToolRegistry,
    research_registry,
)
from fdi.pipeline.companies import CompanyRegistry
from fdi.pipeline.financial_facts import FinancialFactService
from fdi.pipeline.retrieval_service import RetrievalService
from fdi.pipeline.verification import ask_citation, citations_for, evidence_views, verify_figures
from fdi.platform.db.conversation_repository import ConversationRepository
from fdi.platform.db.models import AgentRunRow, AgentToolInvocationRow

log = structlog.get_logger(__name__)

SUPERVISOR_GRAPH: Final = "supervisor"
SUPERVISOR: Final = "supervisor"
SOURCE_SUPERVISOR: Final = "agent_supervisor"
SOURCE_RESEARCH: Final = "agent_research"
SOURCE_VERIFICATION: Final = "agent_verification"
# Specialists the planner may plan for in S7; S8 registers the rest.
SPECIALISTS: Final = (RESEARCH_AGENT,)
# Extra research rounds after verification when key figures failed.
EXTRA_RESEARCH_ROUNDS: Final = 1
# The most Research tasks one plan may hold (the dispatch budget also bounds it;
# the verification task and the extra round need dispatches too).
MAX_PLANNED_TASKS: Final = 5
# A task's iteration cap above its tool budget: room to report findings.
_FINISH_ITERATIONS: Final = 2
_TRANSIENT: Final = (openai.APIConnectionError, openai.APITimeoutError, openai.RateLimitError,
                     openai.InternalServerError, ConnectionError, TimeoutError)
# Stops after which no model may be called again in this run.
_HARD_STOPS: Final = frozenset({StopReason.MAX_TOKENS.value, StopReason.WALL_CLOCK.value})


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


_FENCE: Final = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)


def json_object(content: str | None) -> dict[str, object] | None:
    """The JSON object a model replied with, tolerating code fences and
    prose around it. None when there is none."""
    if not content:
        return None
    text = _FENCE.sub("", content.strip())
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        body = json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return None
    return body if isinstance(body, dict) else None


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
    return f"<report_data>\n{tool_message_content(result)}\n</report_data>"


# --------------------------------------------------------------------------
# The graph
# --------------------------------------------------------------------------


class SupervisorGraph:
    """The supervisor with its Research and Verification agents."""

    name = SUPERVISOR_GRAPH

    def __init__(self, registry: ToolRegistry | None = None) -> None:
        self._registry = registry or research_registry()

    # ------------------------------------------------------------ submit-time

    def budget(self, base: Budget, params: Mapping[str, object]) -> Budget:
        return base

    def recursion_limit(self, budget: Budget) -> int:
        """Supersteps: 4 to plan, one per research iteration (each task's tool
        budget plus room to report) for the first and the extra round, a
        verify after each, and the answer -- a backstop under the budget."""
        per_round = (budget.max_tool_calls_per_task or 8) + _FINISH_ITERATIONS + 1
        return 4 + (EXTRA_RESEARCH_ROUNDS + 1) * per_round * 2 + 10

    def tasks(self, request: str) -> Sequence[tuple[str, str]]:
        return [(SUPERVISOR, "Plan, delegate, verify and answer")]

    def initial_state(self, run: AgentRunRow) -> dict[str, object]:
        params = dict(run.params)
        return {
            "question": run.request, "memory": {}, "intent": "", "understanding": {},
            "scope": {}, "tasks": [], "claims": [], "research_rounds": 0, "outcome": {},
            "stop_reason": None,
            "hint": {"company_id": run.company_id,
                     "conversation_id": run.conversation_id,
                     "fiscal_years": _fiscal_years(_list(params.get("fiscal_years"))),
                     "basis": params.get("basis") if params.get("basis") in (
                         "consolidated", "standalone") else None,
                     "max_rounds": params.get("max_rounds")},
        }

    # ------------------------------------------------------------ model calls

    async def _ask_json(self, ctx: RunContext, prompt: Prompt, user: str, *, step: int,
                        source: str, agent: str, count_step: bool = True,
                        system: str | None = None) -> dict[str, object] | None:
        """One structured model call; one repair attempt if the reply is not
        a JSON object. None when it still is not."""
        messages: list[dict[str, object]] = [
            {"role": "system", "content": system or prompt.text},
            {"role": "user", "content": user},
        ]
        for attempt in range(2):
            resp = await asyncio.to_thread(ctx.agent_client.complete, messages, [])
            await ctx.record_model_step(resp.usage, step=step, source=source,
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
            hint = state.get("hint") or {}
            conversation_id = hint.get("conversation_id")
            if not isinstance(conversation_id, str):
                return {"memory": {}}
            async with ctx.session() as s:
                rows = await ConversationRepository(s).recent_messages(
                    conversation_id, before_run=ctx.run_id, limit=40)
            memory = assemble_memory([(m.role, m.text, m.claims or []) for m in rows])
            return {"memory": memory.body()}

        async def understand(state: SupervisorState) -> dict[str, object]:
            stop = await ctx.guard("step")
            if stop is not None:
                return {"stop_reason": stop.value}
            user = json.dumps({"question": state["question"],
                               "conversation": state.get("memory", {}).get("messages", []),
                               "known_scope": {k: v for k, v in (state.get("hint") or {}).items()
                                               if k in ("company_id", "fiscal_years", "basis")}},
                              ensure_ascii=False)
            body = await self._ask_json(ctx, UNDERSTAND, user, step=0, source=SOURCE_SUPERVISOR,
                                        agent=SUPERVISOR)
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

        for name, fn in (("context", context), ("understand", understand), ("scope", scope),
                         ("plan", plan), ("research", research), ("verify", verify),
                         ("synthesize", synthesize)):
            g.add_node(name, fn, retry_policy=retry)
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
        g.add_edge("synthesize", END)
        return g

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

        company: dict[str, object] | None = None
        async with ctx.session() as s:
            registry = CompanyRegistry(s, ctx.deps.store)
            names = [n for n in _list(u.get("company_names")) if isinstance(n, str)]
            for name in names[:1]:
                res = await registry.resolve_company(name)
                if res.company is not None:
                    company = {"company_id": res.company.id, "name": res.company.name,
                               "reports": [{"doc_id": r.doc_id, "fiscal_year": r.fiscal_year,
                                            "bases": list(r.bases_present)}
                                           for r in res.reports]}
                elif len(res.candidates) > 1:
                    options = ", ".join(c.name for c in res.candidates[:5])
                    return {"outcome": {"kind": "clarification", "text": (
                        f"Which company do you mean by \"{name}\": {options}?")}}
                elif len(res.candidates) == 1:
                    c = res.candidates[0]
                    company = {"company_id": c.id, "name": c.name, "reports": [
                        {"doc_id": r.doc_id, "fiscal_year": r.fiscal_year,
                         "bases": list(r.bases_present)}
                        for r in await registry.company_reports(c.id)]}
                else:
                    return {"outcome": {"kind": "refusal", "text": (
                        f"FDI holds no Reports for a company called \"{name}\".")}}
            if company is None and isinstance(hint.get("company_id"), str):
                view = await registry.get_company(str(hint["company_id"]))
                if view is not None:
                    company = {"company_id": view.id, "name": view.name, "reports": [
                        {"doc_id": r.doc_id, "fiscal_year": r.fiscal_year,
                         "bases": list(r.bases_present)}
                        for r in await registry.company_reports(view.id)]}
        years = _fiscal_years([*_list(u.get("fiscal_years")),
                               *_list(hint.get("fiscal_years"))])
        basis = u.get("basis") or hint.get("basis")
        resolved = {
            "company_id": company["company_id"] if company else None,
            "company_name": company["name"] if company else None,
            "reports": company["reports"] if company else [],
            "fiscal_years": years, "basis": basis,
        }
        await ctx.emit(event(EventType.SCOPE_RESOLVED,
                             company_id=company["company_id"] if company else None,
                             fiscal_years=list(years),
                             basis=basis if isinstance(basis, str) else None,
                             reports=len(_list(resolved["reports"]))))
        return {"scope": resolved}

    # ------------------------------------------------------------ plan

    async def _plan(self, ctx: RunContext, state: SupervisorState) -> dict[str, object]:
        question = state["question"]
        planned = single_task_plan(question, RESEARCH_AGENT)
        if state.get("intent") == Intent.INVESTIGATION.value:
            stop = await ctx.guard("step")
            if stop is None:
                max_tasks = min(ctx.budget.max_dispatches or 10, MAX_PLANNED_TASKS)
                system = (PLAN.text.replace("{max_tasks}", str(max_tasks))
                          .replace("{specialists}", ", ".join(SPECIALISTS)))
                body = await self._ask_json(
                    ctx, PLAN, json.dumps({"question": question, "scope": _scope_line(state)},
                                          ensure_ascii=False),
                    step=1, source=SOURCE_SUPERVISOR, agent=SUPERVISOR, system=system)
                try:
                    planned = validate_plan(plan_from_body(body), specialists=SPECIALISTS,
                                            max_tasks=max_tasks)
                except PlanError as exc:
                    log.info("supervisor.plan_rejected", run_id=ctx.run_id, error=str(exc))
                    planned = single_task_plan(question, RESEARCH_AGENT)
        tasks = [_task_state(t, i) for i, t in enumerate(planned)]
        await ctx.emit(event(EventType.PLAN_CREATED, tasks=len(tasks),
                             specialists=sorted({t.specialist for t in planned})))
        return {"tasks": tasks}

    # ------------------------------------------------------------ research

    def _after_research(self, state: SupervisorState) -> str:
        if state.get("stop_reason"):
            return "verify"
        open_ = [t for t in state.get("tasks", []) if t.get("status") in ("pending", "running")]
        return "research" if open_ else "verify"

    async def _research(self, ctx: RunContext, state: SupervisorState) -> dict[str, object]:
        tasks = [dict(t) for t in state.get("tasks", [])]
        plan = [PlannedTask(key=str(t["key"]), specialist=str(t["specialist"]),
                            description=str(t["description"]),
                            depends_on=tuple(str(d) for d in _list(t.get("depends_on"))))
                for t in tasks]
        done = {str(t["key"]) for t in tasks if t.get("status") in ("done", "stopped")}
        running = {str(t["key"]) for t in tasks if t.get("status") == "running"}
        stop_reason: str | None = None
        for p in ready(plan, done=done, running=running,
                       max_parallel=ctx.budget.max_parallel_tasks):
            stop = await ctx.guard("dispatch")
            if stop is not None:
                stop_reason = stop.value
                break
            t = next(x for x in tasks if x["key"] == p.key)
            t["task_id"] = await ctx.add_task(specialist=p.specialist,
                                              description=p.description,
                                              dependencies=list(p.depends_on))
            t["status"] = "running"
        if stop_reason is not None:
            # No budget to start what is left: those tasks never ran.
            for t in tasks:
                if t.get("status") == "pending":
                    t["status"] = "stopped"
        active = [t for t in tasks if t.get("status") == "running"]
        results = await asyncio.gather(*(self._iterate(ctx, state, t) for t in active))
        by_key = {str(r["key"]): r for r in results}
        tasks = [by_key.get(str(t["key"]), t) for t in tasks]
        hard = next((r.get("_stop") for r in results if r.get("_stop") in _HARD_STOPS), None)
        for t in tasks:
            t.pop("_stop", None)
        out: dict[str, object] = {"tasks": tasks}
        if hard or stop_reason:
            out["stop_reason"] = hard or stop_reason
        return out

    def _research_messages(self, state: SupervisorState, t: Mapping[str, object],
                           results: Mapping[tuple[int, str], AgentToolInvocationRow]
                           ) -> list[dict[str, object]]:
        memory = state.get("memory") or {}
        intro = {
            "task": t["description"], "question": state["question"],
            "scope": _scope_line(state),
            "company_id": (state.get("scope") or {}).get("company_id"),
            "reports": (state.get("scope") or {}).get("reports", []),
            "already_verified": memory.get("verified_claims", []),
        }
        messages: list[dict[str, object]] = [
            {"role": "system", "content": RESEARCH.text},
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

    async def _iterate(self, ctx: RunContext, state: SupervisorState,
                       task: dict[str, object]) -> dict[str, object]:
        """One iteration of one Research task: a model call, then its tool
        calls -- or its findings, which end the task."""
        t = dict(task)
        iteration = _int(t.get("iteration"))
        tool_calls = _int(t.get("tool_calls"))
        limit = ctx.budget.max_tool_calls_per_task or 8
        hint = state.get("hint") or {}
        if isinstance(hint.get("max_rounds"), int):
            limit = min(limit, _int(hint["max_rounds"]))
        stop = await ctx.guard("tool", task_tool_calls=tool_calls)
        if stop is not None and stop.value in _HARD_STOPS:
            await ctx.finish_task(str(t["task_id"]), TaskStatus.CANCELLED,
                                  error=f"stopped: {stop.value}")
            return t | {"status": "stopped", "_stop": stop.value}
        finishing = stop is not None or iteration >= limit + _FINISH_ITERATIONS - 1
        invocations = {(r.step, r.tool_call_id): r for r in await ctx.invocations()}
        messages = self._research_messages(state, t, invocations)
        if finishing:
            messages.append({"role": "user", "content": (
                "Your tool budget for this task is spent. Reply now with your findings "
                "JSON, citing only Evidence you already have.")})
        schemas = [] if finishing else self._registry.schemas_for(RESEARCH_AGENT)
        resp = await asyncio.to_thread(ctx.agent_client.complete, messages, schemas)
        await ctx.record_model_step(resp.usage, step=iteration, source=SOURCE_RESEARCH,
                                    count_step=False, agent=RESEARCH_AGENT)
        if resp.tool_calls and not finishing:
            step_key = _int(t.get("ordinal")) * 1000 + iteration
            calls = [{"id": c.id, "name": c.name, "arguments": dict(c.arguments)}
                     for c in resp.tool_calls]
            made = 0
            for ordinal, call in enumerate(calls):
                if (step_key, call["id"]) in invocations:
                    made += 1
                    continue
                stop = await ctx.guard("tool", task_tool_calls=tool_calls + made)
                if stop is not None:
                    break
                await self._call_tool(ctx, state, t, step_key, ordinal, call)
                made += 1
            rounds = [*_list(t.get("rounds")), {"step": step_key, "calls": calls[:made]}]
            return t | {"rounds": rounds, "iteration": iteration + 1,
                        "tool_calls": tool_calls + made}
        body = json_object(resp.content)
        claims: list[dict[str, object]] = []
        raw = body.get("claims") if body else None
        if isinstance(raw, list):
            for i, c in enumerate(raw):
                claim = claim_from_body(c) if isinstance(c, Mapping) else None
                if claim is not None:
                    claims.append(claim_body(_scoped(claim, state, f"{t['key']}.{i + 1}",
                                                     str(t["key"]))))
        await ctx.finish_task(str(t["task_id"]), TaskStatus.COMPLETED)
        summary = str(body.get("summary") or "") if body else (resp.content or "")[:500]
        return t | {"status": "done", "claims": claims, "summary": summary,
                    "iteration": iteration + 1}

    async def _call_tool(self, ctx: RunContext, state: SupervisorState,
                         t: Mapping[str, object], step: int, ordinal: int,
                         call: Mapping[str, object]) -> None:
        name = str(call["name"])
        arguments = call["arguments"] if isinstance(call["arguments"], Mapping) else {}
        await ctx.emit(event(EventType.TOOL_STARTED, tool=name, step=step,
                             agent=RESEARCH_AGENT))
        started = asyncio.get_running_loop().time()
        company_id = (state.get("scope") or {}).get("company_id")
        async with ctx.session() as s:
            env = ToolEnv(session=s, store=ctx.deps.store, embedder=ctx.deps.embedder,
                          vector_store=ctx.deps.vector_store,
                          company_id=company_id if isinstance(company_id, str) else None)
            outcome = await self._registry.call(RESEARCH_AGENT, name, arguments, env)
            await s.rollback()  # tools only read
        duration_ms = int((asyncio.get_running_loop().time() - started) * 1000)
        evidence = len(outcome.evidence_ids)
        events = [event(EventType.TOOL_COMPLETED, tool=name, step=step,
                        ok=outcome.error is None, duration_ms=duration_ms, evidence=evidence)]
        if evidence:
            events.append(event(EventType.EVIDENCE_FOUND, tool=name, count=evidence))
        await ctx.record_tool_call(AgentToolInvocationRow(
            id=str(uuid.uuid4()), run_id=ctx.run_id, task_id=str(t["task_id"]), step=step,
            ordinal=ordinal, tool_call_id=str(call["id"]), tool=name,
            write_class=outcome.write_class.value,
            arguments=outcome.arguments if outcome.arguments is not None else dict(arguments),
            status="failed" if outcome.error else "completed", result=outcome.result,
            error=outcome.error, evidence_count=evidence, duration_ms=duration_ms,
        ), *events)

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
        # or when research found nothing -- within budget, never twice.
        stopped = bool(state.get("stop_reason"))
        rounds = int(state.get("research_rounds") or 0)
        failed = [c for c in claims if c.kind is ClaimKind.FIGURE
                  and c.status is not ClaimStatus.VERIFIED]
        if not stopped and rounds < EXTRA_RESEARCH_ROUNDS and (failed or not claims):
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
            body = await self._ask_json(ctx, VERIFY, as_data(payload), step=2,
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
                resp = await asyncio.to_thread(ctx.agent_client.complete, [
                    {"role": "system", "content": SYNTHESIZE.text},
                    {"role": "user", "content": json.dumps(
                        {"question": state["question"], "scope": lead}, ensure_ascii=False)
                     + "\n" + as_data({"verified_claims": numbered})},
                ], [])
                await ctx.record_model_step(resp.usage, step=3, source=SOURCE_SUPERVISOR,
                                            agent=SUPERVISOR)
                text = resp.content or ""
            else:
                stop_reason = stop_reason or stop.value
        if text is None:
            policy_text, replaced = render_answer(verified, lead=lead), False
        else:
            # Figures the Invitee wrote, and those in the scope line (a Company
            # name may carry digits), are not claims FDI makes.
            outcome = enforce(text, verified, lead=lead,
                              allowed=[*figures_in(state["question"]), *figures_in(lead)])
            policy_text, replaced = outcome.text, outcome.replaced
            if replaced:
                log.warning("supervisor.answer_policy_replaced", run_id=ctx.run_id,
                            offending=list(outcome.offending))
        async with ctx.session() as s:
            retrieval = RetrievalService(session=s, store=ctx.deps.store)
            citations = await citations_for(retrieval, verified)
            await s.rollback()
        return {"outcome": {
            "kind": "answer", "text": policy_text, "policy_replaced": replaced,
            "claims": [claim_body(c) for c in claims],
            "not_verified": not_verified_section(claims), "citations": citations,
        }, "stop_reason": stop_reason}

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
        status = RunStatus.COMPLETED_PARTIAL if stop_reason else RunStatus.COMPLETED
        trace = [{"round": r.step, "tool": r.tool, "arguments": dict(r.arguments),
                  "result": r.result, "error": r.error} for r in await ctx.invocations()]
        result = {"kind": kind, "answer": text, "intent": final.get("intent"), "scope": scope,
                  "claims": claims, "not_verified": not_verified, "citations": citations,
                  "policy_replaced": bool(o.get("policy_replaced"))}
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
            versions={"prompts": versions(), "models": await ctx.models_used(),
                      "graph": SUPERVISOR_GRAPH},
        )


def _task_state(t: PlannedTask, ordinal: int) -> TaskState:
    return {"key": t.key, "specialist": t.specialist, "description": t.description,
            "depends_on": list(t.depends_on), "ordinal": ordinal + 1, "task_id": None,
            "status": "pending", "iteration": 0, "tool_calls": 0, "rounds": [],
            "claims": [], "summary": ""}


def _scoped(claim: Claim, state: SupervisorState, claim_id: str, task_key: str) -> Claim:
    """A proposed Claim completed from the run's scope: its Company, and the
    basis when the scope fixed one and the Claim named none."""
    scope = state.get("scope") or {}
    company = scope.get("company_id")
    basis = scope.get("basis")
    return replace(
        claim, claim_id=claim_id, task_id=task_key, status=ClaimStatus.PENDING, checks=(),
        company_id=claim.company_id or (company if isinstance(company, str) else None),
        basis=claim.basis or (basis if isinstance(basis, str) else None),
    )


def _scope_line(state: SupervisorState) -> str:
    scope = state.get("scope") or {}
    name = scope.get("company_name")
    years = scope.get("fiscal_years") or []
    reports = scope.get("reports") or []
    basis = scope.get("basis")
    if not name:
        return "Scope: all Reports FDI holds."
    covered = _list(years) or sorted({str(r.get("fiscal_year")) for r in _list(reports)
                                      if isinstance(r, Mapping) and r.get("fiscal_year")},
                                     reverse=True)
    parts = [f"Company: {name}"]
    if covered:
        parts.append(f"Fiscal years: {', '.join(str(y) for y in covered)}")
    parts.append(f"Basis: {basis}" if basis else "Basis: as each figure states")
    return "Scope -- " + "; ".join(parts) + "."
