"""The payload contract of the Run events the Research chat draws inline (UX4,
#85, ADR-0021).

An event's `payload` is served as a free-form object (`ConversationEventOut`,
`RunEventOut`), because a Run has many event types and a newer backend may
add more. The activity block, though, depends on the exact fields of a few:
the plan, each task, each tool call and each Approval. Those are pinned here
as models, so

* `fdi.api.v1.openapi` publishes them as components of the committed OpenAPI
  document, and the frontend's generated types (`lib/api/v1.d.ts`) carry
  them -- a field renamed here fails the frontend's typecheck;
* `tests/unit/test_run_event_contract.py` builds each event the way the
  runtime does and validates it against its model, and the integration
  contract test validates the events a real run persisted.

Every field is a scalar or a flat list of scalars (`fdi.modules.agents.domain.runtime`).
Text fields are bounded there: a task title, a tool's argument summary and
result preview, an Approval's reason and impact. None carries model prose
beyond a task's bounded title (ADR-0021).
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict


class _Payload(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PlanCreatedPayload(_Payload):
    """`plan.created`: the checklist, one item per planned task in order."""

    tasks: int
    specialists: list[str]
    task_keys: list[str]
    task_specialists: list[str]
    task_titles: list[str]


class TaskStartedPayload(_Payload):
    """`task.started`: a specialist began a task. `key` is the plan item it
    carries out (absent for a task no plan listed, such as verification); a
    retried step starts a new task under the same key."""

    task_id: str
    specialist: str
    agent: str
    title: str
    key: str | None = None


class TaskCompletedPayload(_Payload):
    """`task.completed`: how the task ended (`completed`, `failed`,
    `cancelled`, `needs_review`), with a bounded error when it stopped.
    `truncated`: the per-task tool budget or iteration cap forced the task
    to finish before it was done (O5)."""

    task_id: str
    status: str
    specialist: str | None = None
    agent: str | None = None
    title: str | None = None
    error: str | None = None
    truncated: bool = False


class ToolStartedPayload(_Payload):
    """`tool.started`: one tool call, as the row shows it. `call_id` pairs it
    with its `tool.completed`; `task_id` nests it under its task."""

    tool: str
    step: int
    call_id: str
    task_id: str | None = None
    args: str
    agent: str | None = None


class ToolCompletedPayload(_Payload):
    """`tool.completed`: the same call, finished -- its duration, Evidence
    count and a bounded structural preview of the result. `rejected` marks a
    call the Invitee's rejection stopped (it never ran)."""

    tool: str
    step: int
    call_id: str
    task_id: str | None = None
    args: str
    agent: str | None = None
    ok: bool
    duration_ms: int
    evidence: int
    preview: str
    rejected: bool | None = None


class ApprovalRequestedPayload(_Payload):
    """`approval.requested`: what the agent wants to do (`action`, `summary`
    of its arguments), why it asks (`reason`) and what it would cost or
    change (`impact`, when known)."""

    approval_id: str
    action: str
    reason: str | None = None
    impact: str | None = None
    summary: str
    tool: str | None = None
    agent: str | None = None
    call_id: str | None = None
    task_id: str | None = None


class ApprovalDecidedPayload(_Payload):
    """`approval.decided`: who decided, how, and their note."""

    approval_id: str
    decision: Literal["approved", "rejected"]
    action: str
    note: str | None = None
    decided_by: str
    decided_by_email: str | None = None


RUN_EVENT_PAYLOADS: dict[str, type[_Payload]] = {
    "plan.created": PlanCreatedPayload,
    "task.started": TaskStartedPayload,
    "task.completed": TaskCompletedPayload,
    "tool.started": ToolStartedPayload,
    "tool.completed": ToolCompletedPayload,
    "approval.requested": ApprovalRequestedPayload,
    "approval.decided": ApprovalDecidedPayload,
}
