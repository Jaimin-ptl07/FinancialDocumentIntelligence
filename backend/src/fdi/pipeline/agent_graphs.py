"""The agent graphs the runtime can run (S6). One today: `ask`.

`ask` is `/ask`'s seven-tool loop (fdi.modules.agents.runtime.ask.answer_question) re-hosted
as a single agent on the runtime, so that `/ask` proves the runtime on a real
workload before the specialists land (S7/S8). It must answer exactly as the
loop did -- the same system prompt, the same tool schemas in the same order,
the same message sequence (each tool result bounded by
`tool_message_content`), the same exhaustion answer -- and S1 measures that.

    START -> agent --(tool calls)--> tools --> agent ... --(answer|stop)--> END

`agent` makes one model call; `tools` runs that call's tool calls. Each is
one checkpointed step, so a run killed mid-way resumes at the step it was on:
* the model call of a step that never checkpointed is made again (its spend
  is real and recorded twice; the run's usage says so);
* tool calls already made in an interrupted `tools` step are NOT made again --
  each is recorded on `agent_tool_invocation` keyed by (run, step, call id)
  and skipped on replay.

Graph state holds only the calls each step made (name, id, arguments) and
the final answer; tool RESULTS are on `agent_tool_invocation` and are read
back to rebuild the model's messages (design §5.1: large content out of state).
"""

import json
import time
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Final, TypedDict

import openai
import structlog
from langgraph.graph import END, START, StateGraph
from langgraph.types import RetryPolicy, interrupt

from fdi.modules.agents.domain.responses import (
    dedup_citations,
    extract_citations,
    tool_message_content,
)
from fdi.modules.agents.domain.runtime import (
    ApprovalStatus,
    Budget,
    EventType,
    RunStatus,
    StopReason,
    event,
    needs_approval,
    tool_argument_summary,
    tool_result_preview,
)
from fdi.modules.agents.runtime.ask import exhausted_answer
from fdi.modules.agents.runtime.runs import (
    GraphSpec,
    RunCancelled,
    RunContext,
    RunOutcome,
    traced_node,
)
from fdi.modules.agents.runtime.toolbox import ToolBox, retrieval_toolbox
from fdi.modules.agents.tools.registry import consequential_reason
from fdi.platform.config import Settings
from fdi.platform.db.models import AgentRunRow, AgentToolInvocationRow
from fdi.shared.llm.call import Operation

log = structlog.get_logger(__name__)

ASK_GRAPH: Final = "ask"
DEFAULT_MAX_ROUNDS: Final = 5
USAGE_SOURCE: Final = "ask_agent"

# Transient model/transport failures a step is retried on, up to the run's
# `max_retries_per_task` (design §13.4: bounded retry with backoff). Control
# flow (cancellation, a lost lease) and programming errors are never retried.
_TRANSIENT: Final = (
    openai.APIConnectionError, openai.APITimeoutError, openai.RateLimitError,
    openai.InternalServerError, ConnectionError, TimeoutError,
)


def _retry_on(exc: Exception) -> bool:
    return isinstance(exc, _TRANSIENT) and not isinstance(exc, RunCancelled)


class ToolCallState(TypedDict):
    id: str
    name: str
    arguments: dict[str, object]


class StepState(TypedDict):
    step: int
    calls: list[ToolCallState]


class AskState(TypedDict, total=False):
    question: str
    rounds: list[StepState]
    pending: StepState | None
    answer: str | None
    stop_reason: str | None


def _assistant_message(step: StepState) -> dict[str, object]:
    return {
        "role": "assistant",
        "tool_calls": [
            {"id": c["id"], "type": "function",
             "function": {"name": c["name"], "arguments": json.dumps(c["arguments"])}}
            for c in step["calls"]
        ],
    }


def build_messages(
    question: str, rounds: Sequence[StepState],
    results: Mapping[tuple[int, str], AgentToolInvocationRow], *, system: str,
) -> list[dict[str, object]]:
    """The model's messages for the next step, rebuilt from state + the tool
    audit -- the exact sequence `answer_question` accumulates in memory.
    `system` is the run's pinned `ask` prompt text."""
    messages: list[dict[str, object]] = [
        {"role": "system", "content": system},
        {"role": "user", "content": question},
    ]
    for step in rounds:
        messages.append(_assistant_message(step))
        for call in step["calls"]:
            row = results.get((step["step"], call["id"]))
            result: object = row.result if row is not None else {
                "error": "this tool call was not made (the run stopped first)"}
            messages.append({"role": "tool", "tool_call_id": call["id"],
                             "content": tool_message_content(result)})
    return messages


class AskGraph:
    """`/ask` as an Agent run graph (see the module docstring)."""

    name = ASK_GRAPH

    def __init__(self, toolbox: ToolBox | None = None, *, max_tool_calls: int = 25) -> None:
        self._toolbox = toolbox or retrieval_toolbox()
        self._max_tool_calls = max_tool_calls

    # ------------------------------------------------------------ submit-time

    def budget(self, base: Budget, params: Mapping[str, object]) -> Budget:
        """`/ask`'s rounds are its step budget: `max_rounds` (default 5) model
        calls, never more than configuration allows. Its tool-call cap is its
        own (configuration's `agent_ask_max_tool_calls`), not the specialist
        default -- see Settings for why."""
        rounds = params.get("max_rounds")
        max_rounds = rounds if isinstance(rounds, int) and rounds >= 1 else DEFAULT_MAX_ROUNDS
        widened = replace(base, max_tool_calls_per_task=self._max_tool_calls)
        return widened.narrowed(max_steps=max_rounds)

    def tasks(self, request: str) -> Sequence[tuple[str, str]]:
        return [("ask", "Answer the question from the ingested filings, with citations")]

    def initial_state(self, run: AgentRunRow) -> dict[str, object]:
        return {"question": run.request, "rounds": [], "pending": None,
                "answer": None, "stop_reason": None}

    # ------------------------------------------------------------ the graph

    def build(self, ctx: RunContext) -> StateGraph:  # type: ignore[type-arg]
        toolbox = self._toolbox
        retry = RetryPolicy(max_attempts=ctx.budget.max_retries_per_task + 1,
                            retry_on=_retry_on)

        async def agent(state: AskState) -> dict[str, object]:
            rounds = list(state.get("rounds") or [])
            stop = await ctx.guard("step")
            if stop is not None:
                return {"stop_reason": stop.value, "pending": None}
            invocations = {(r.step, r.tool_call_id): r for r in await ctx.invocations()}
            prompt = ctx.prompt("ask")
            messages = build_messages(state["question"], rounds, invocations,
                                      system=prompt.text)
            step = len(rounds)
            meta = prompt.meta(Operation.ASK_TURN, agent=ASK_GRAPH, task_id=ctx.task_id,
                               step=step)
            resp = await ctx.complete(messages, toolbox.schemas, meta=meta,
                                      source=USAGE_SOURCE)
            await ctx.record_model_step(resp.usage, step=step, source=USAGE_SOURCE, meta=meta)
            if resp.tool_calls is None:
                return {"answer": resp.content or "", "pending": None}
            return {"pending": {"step": step, "calls": [
                {"id": tc.id, "name": tc.name, "arguments": dict(tc.arguments)}
                for tc in resp.tool_calls
            ]}}

        async def tools(state: AskState) -> dict[str, object]:
            pending = state.get("pending")
            assert pending is not None
            rounds = list(state.get("rounds") or [])
            for ordinal, call in enumerate(pending["calls"]):
                if await ctx.invocation(pending["step"], call["id"]) is not None:
                    continue  # made before this step was interrupted
                stop = await ctx.guard("tool", task_tool_calls=await ctx.task_tool_calls())
                if stop is not None:
                    return {"rounds": [*rounds, pending], "pending": None,
                            "stop_reason": stop.value}
                rejected = await self._call(ctx, pending["step"], ordinal, call)
                if rejected:
                    return {"rounds": [*rounds, pending], "pending": None,
                            "stop_reason": StopReason.APPROVAL_REJECTED.value}
            return {"rounds": [*rounds, pending], "pending": None}

        def route(state: AskState) -> str:
            if state.get("answer") is not None or state.get("stop_reason"):
                return END
            return "tools" if state.get("pending") else END

        graph: StateGraph = StateGraph(AskState)  # type: ignore[type-arg]
        graph.add_node("agent", traced_node("agent", agent), retry_policy=retry)
        graph.add_node("tools", traced_node("tools", tools), retry_policy=retry)
        graph.add_edge(START, "agent")
        graph.add_conditional_edges("agent", route, ["tools", END])
        # A step that stopped mid-way (budget, rejected Approval) ends the run
        # here; only a completed step goes back to the model.
        graph.add_conditional_edges(
            "tools", lambda s: END if s.get("stop_reason") else "agent", ["agent", END])
        return graph

    async def _call(self, ctx: RunContext, step: int, ordinal: int,
                    call: ToolCallState) -> bool:
        """Make one tool call and record it. True if an Invitee rejected it."""
        name, arguments = call["name"], call["arguments"]
        tool = self._toolbox.get(name)
        write_class = tool.write_class if tool is not None else None
        # What the activity row shows (UX4, #85): bounded, never the prose.
        shown = {"call_id": call["id"], "task_id": ctx.task_id,
                 "args": tool_argument_summary(arguments)}
        if tool is not None and needs_approval(tool.write_class):
            approval = await ctx.approval(tool_call_key=f"{step}:{call['id']}", action=name,
                                          arguments=arguments,
                                          reason=consequential_reason(name), tool=name,
                                          call_id=call["id"])
            if approval.status == ApprovalStatus.PENDING.value:
                # Pause here; the checkpoint keeps this step. When the
                # decision arrives the run is re-dispatched, this step runs
                # again from the top (calls already made are skipped), and the
                # decision is read from the Approval row, not the resume value.
                interrupt({"approval_id": approval.id, "action": name})
            if approval.status != ApprovalStatus.APPROVED.value:
                if approval.status == ApprovalStatus.WITHDRAWN.value:
                    raise RunCancelled(ctx.run_id)
                await ctx.record_tool_call(AgentToolInvocationRow(
                    id=str(uuid.uuid4()), run_id=ctx.run_id, task_id=ctx.task_id, step=step,
                    ordinal=ordinal, tool_call_id=call["id"], tool=name,
                    write_class=tool.write_class.value,
                    arguments=tool.validate(arguments) or dict(arguments),
                    status="rejected", result={"error": "the Invitee rejected this action"},
                    error="approval_rejected", evidence_count=0, duration_ms=0,
                ), event(EventType.TOOL_COMPLETED, tool=name, step=step, ok=False,
                         rejected=True, duration_ms=0, evidence=0,
                         preview="not run: you rejected it", **shown))
                return True

        await ctx.emit(event(EventType.TOOL_STARTED, tool=name, step=step, **shown))
        started = time.monotonic()
        async with ctx.session() as s:
            if tool is None:
                result: dict[str, object] = {"error": f"unknown tool {name!r}"}
            else:
                result = await tool.call(arguments, ctx.tool_context(s))
            # A tool may have written through the session (usage rows): keep it.
            await s.commit()
        duration_ms = int((time.monotonic() - started) * 1000)
        error = result.get("error") if isinstance(result, Mapping) else None
        citations = extract_citations(name, arguments, result)
        validated = tool.validate(arguments) if tool is not None else None
        events = [event(EventType.TOOL_COMPLETED, tool=name, step=step, ok=error is None,
                        duration_ms=duration_ms, evidence=len(citations),
                        preview=tool_result_preview(result), **shown)]
        if citations:
            events.append(event(EventType.EVIDENCE_FOUND, tool=name, count=len(citations)))
        await ctx.record_tool_call(AgentToolInvocationRow(
            id=str(uuid.uuid4()), run_id=ctx.run_id, task_id=ctx.task_id, step=step,
            ordinal=ordinal, tool_call_id=call["id"], tool=name,
            write_class=(write_class.value if write_class is not None else "read_only"),
            arguments=validated if validated is not None else dict(arguments),
            status="failed" if error is not None else "completed",
            result=result, error=str(error) if error is not None else None,
            evidence_count=len(citations), duration_ms=duration_ms,
        ), *events)
        return False

    # ------------------------------------------------------------ outcome

    async def outcome(self, ctx: RunContext, final: Mapping[str, object]) -> RunOutcome:
        """The run's result, and the job body `/ask` has always returned:
        {answer, citations, tool_trace}."""
        invocations = await ctx.invocations()
        trace: list[dict[str, object]] = []
        raw: list[dict[str, object]] = []
        for row in invocations:
            trace.append({"round": row.step, "tool": row.tool,
                          "arguments": self._model_arguments(final, row),
                          "result": row.result, "error": self._trace_error(row)})
            raw.extend(extract_citations(row.tool, self._model_arguments(final, row),
                                         row.result))
        citations = dedup_citations(raw)
        answer = final.get("answer")
        stop = final.get("stop_reason")
        if isinstance(answer, str):
            status, stop_reason, text = RunStatus.COMPLETED, None, answer
        else:
            stop_reason = StopReason(stop) if isinstance(stop, str) else StopReason.MAX_STEPS
            status = RunStatus.COMPLETED_PARTIAL
            text = exhausted_answer(ctx.budget.max_steps or DEFAULT_MAX_ROUNDS) \
                if stop_reason is StopReason.MAX_STEPS else _stopped_answer(stop_reason)
            log.warning("ask.stopped", run_id=ctx.run_id, stop_reason=stop_reason.value)
        body = {"answer": text, "citations": citations, "tool_trace": trace}
        return RunOutcome(
            status=status, stop_reason=stop_reason,
            result={"answer": text, "citations": citations},
            job_result=body, citations=len(citations),
            versions={**ctx.pinned.as_record(), "graph": ASK_GRAPH},
        )

    @staticmethod
    def _model_arguments(final: Mapping[str, object], row: AgentToolInvocationRow
                         ) -> dict[str, object]:
        """The arguments exactly as the model sent them (the trace has always
        shown those, not the validated form the audit keeps)."""
        rounds = final.get("rounds")
        if isinstance(rounds, list):
            for step in rounds:
                if isinstance(step, Mapping) and step.get("step") == row.step:
                    for call in step.get("calls") or []:
                        if isinstance(call, Mapping) and call.get("id") == row.tool_call_id:
                            args = call.get("arguments")
                            if isinstance(args, Mapping):
                                return dict(args)
        return dict(row.arguments)

    @staticmethod
    def _trace_error(row: AgentToolInvocationRow) -> object:
        result = row.result
        return result.get("error") if isinstance(result, Mapping) else None


_STOP_TEXT: Final = {
    StopReason.MAX_TOOL_CALLS: "its tool-call budget",
    StopReason.MAX_TOKENS: "its token budget",
    StopReason.WALL_CLOCK: "its time budget",
    StopReason.DAILY_SPEND_CAP: "your daily spend limit",
    StopReason.MAX_DISPATCHES: "its dispatch budget",
    StopReason.APPROVAL_REJECTED: "a rejected Approval",
}


def _stopped_answer(reason: StopReason) -> str:
    return (f"Could not fully answer: the run stopped at {_STOP_TEXT.get(reason, reason.value)}."
            " The citations below are what it had found.")


def budget_from_settings(settings: Settings) -> Budget:
    """Configuration's Agent run budget (design §4.1 defaults)."""
    return Budget(
        max_steps=settings.agent_max_steps, max_dispatches=settings.agent_max_dispatches,
        max_tool_calls_per_task=settings.agent_max_tool_calls_per_task,
        max_parallel_tasks=settings.agent_max_parallel_tasks,
        max_retries_per_task=settings.agent_max_retries_per_task,
        max_tokens=settings.agent_max_tokens,
        wall_clock_seconds=settings.agent_wall_clock_seconds,
        max_model_retries=settings.agent_max_model_retries,
    )


def default_graphs(*, ask_max_tool_calls: int = 25) -> dict[str, GraphSpec]:
    """Every graph a run can be. `supervisor` (S7/S8) answers `/ask`,
    Conversations and Research sessions; `research_report` (S8) writes a
    Research report from a session; `ask` (S6's single agent) stays registered
    so a run queued before S7 deployed still finishes on the graph it was
    submitted for."""
    from fdi.pipeline.agent_registry import agent_registry
    from fdi.pipeline.research_reports import RESEARCH_REPORT_GRAPH, ResearchReportGraph
    from fdi.pipeline.supervisor import SUPERVISOR_GRAPH, SupervisorGraph

    registry = agent_registry()
    return {ASK_GRAPH: AskGraph(max_tool_calls=ask_max_tool_calls),
            SUPERVISOR_GRAPH: SupervisorGraph(registry),
            RESEARCH_REPORT_GRAPH: ResearchReportGraph(registry)}
