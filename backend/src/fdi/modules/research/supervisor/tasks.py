"""Helpers of the `plan` and `work` nodes: a specialist's pinned prompt, deferring
the reporting task, the spans of calls the supervisor did not make and of each
specialist turn, and a planned task's initial state. Cut out of the graph module
when Task 17 split it; bodies verbatim."""

from collections.abc import Awaitable, Mapping, Sequence
from dataclasses import replace

from fdi.modules.agents import (
    REPORTING,
    RESEARCH,
    RunContext,
)
from fdi.modules.agents.domain.plan import (
    PlannedTask,
)
from fdi.modules.research.supervisor.output import (
    report_kind,
)
from fdi.modules.research.supervisor.state import (
    AGENT_PROMPTS,
    TaskState,
    as_list,
    as_map,
)
from fdi.observability import tracing
from fdi.shared.llm.call import Prompt


def specialist_prompt(ctx: RunContext, specialist: str) -> Prompt:
    """The run's pinned prompt for a tool-using specialist; an unknown one
    runs as research."""
    return ctx.prompt(AGENT_PROMPTS.get(specialist, AGENT_PROMPTS[RESEARCH]))


def defer_reporting(planned: Sequence[PlannedTask], body: Mapping[str, object] | None
                     ) -> tuple[list[PlannedTask], dict[str, object]]:
    """The plan without its reporting task (at most one; it runs after
    `record`, from the saved Findings), and that task's request. Dependencies
    on it are dropped: nothing may wait on the report."""
    raw = {str(t.get("key")): t for t in as_list(as_map(body).get("tasks"))
           if isinstance(t, Mapping)}
    report: dict[str, object] = {}
    kept: list[PlannedTask] = []
    reporting = {t.key for t in planned if t.specialist == REPORTING}
    for t in planned:
        if t.specialist == REPORTING:
            if not report:
                report = {"key": t.key, "instructions": t.description,
                          "kind": report_kind(as_map(raw.get(t.key)).get("report_kind")).value}
            continue
        kept.append(replace(t, depends_on=tuple(d for d in t.depends_on if d not in reporting)))
    return kept, report


def unmade_tool_span(name: str, specialist: str, *, outside_scope: bool = False,
                      approval: str = "none", error_kind: str | None = None) -> None:
    """An `agent.tool` span for a call the supervisor did not make -- outside
    the pinned scope, or held for (or refused by) the Invitee's Approval --
    so the trace shows every call the model asked for (O2)."""
    with tracing.span("agent.tool", {
            "fdi.tool": name, "fdi.specialist": specialist, "fdi.outside_scope": outside_scope,
            "fdi.approval": approval, "fdi.tool.ok": False if error_kind else None,
            "fdi.tool.error_kind": error_kind, "fdi.evidence_count": 0}):
        pass


async def in_task(operation: str, t: Mapping[str, object],
                   work: Awaitable[dict[str, object]]) -> dict[str, object]:
    """One specialist's turn in its own `agent.specialist` span, with its
    Agent task bound for every span and log line under it (S10)."""
    task_id = t.get("task_id")
    with tracing.bind(task_id=str(task_id) if task_id else None), tracing.span(
            "agent.specialist", {"fdi.specialist": str(t.get("specialist") or ""),
                                 "fdi.operation": operation}):
        return await work


def task_state(t: PlannedTask, ordinal: int) -> TaskState:
    return {"key": t.key, "specialist": t.specialist, "description": t.description,
            "depends_on": list(t.depends_on), "ordinal": ordinal + 1, "task_id": None,
            "status": "pending", "iteration": 0, "tool_calls": 0, "rounds": [],
            "pending": None, "claims": [], "summary": ""}
