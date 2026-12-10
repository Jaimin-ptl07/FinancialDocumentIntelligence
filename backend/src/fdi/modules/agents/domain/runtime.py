"""The agent runtime's pure rules (S6, ADR-0008): Agent run statuses, execution
budgets, tool write classes and Run event payloads. No I/O, no clock (callers
pass `now`), no LangGraph -- `.importlinter` forbids a `domain` importing it.

The runtime in `fdi.modules.agents.runtime` asks these functions three things
between every graph step: may the run take another step (`budget_stop`), what
does the Invitee see happen (`event`), and does this tool need an Approval
(`WriteClass`). Keeping them here makes the rules testable without a graph,
a model or a database.
"""

from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from enum import StrEnum
from typing import Final


class RunStatus(StrEnum):
    """An Agent run's status. `completed_partial` is a run that stopped at its
    budget, or on a rejected Approval, and still returns what it found."""

    QUEUED = "queued"
    RUNNING = "running"
    AWAITING_APPROVAL = "awaiting_approval"
    COMPLETED = "completed"
    COMPLETED_PARTIAL = "completed_partial"
    FAILED = "failed"
    CANCELLED = "cancelled"


TERMINAL_RUN_STATUSES: Final = frozenset({
    RunStatus.COMPLETED, RunStatus.COMPLETED_PARTIAL, RunStatus.FAILED, RunStatus.CANCELLED,
})
# A run a worker may pick up: queued, or running (a resume after a lost worker).
CLAIMABLE_RUN_STATUSES: Final = frozenset({RunStatus.QUEUED, RunStatus.RUNNING})


class TaskStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    NEEDS_REVIEW = "needs_review"


class ApprovalStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    # The run was cancelled while the Approval was pending.
    WITHDRAWN = "withdrawn"


class WriteClass(StrEnum):
    """What a tool may change (design §13.2). Only a consequential write
    pauses the run for an Approval; a controlled write is authorised and
    validated by the tool itself."""

    READ_ONLY = "read_only"
    CONTROLLED_WRITE = "controlled_write"
    CONSEQUENTIAL_WRITE = "consequential_write"


def needs_approval(write_class: WriteClass) -> bool:
    return write_class is WriteClass.CONSEQUENTIAL_WRITE


class StopReason(StrEnum):
    """Why a run ended before its graph did."""

    MAX_STEPS = "max_steps"
    MAX_DISPATCHES = "max_dispatches"
    MAX_TOOL_CALLS = "max_tool_calls"
    MAX_TOKENS = "max_tokens"
    WALL_CLOCK = "wall_clock"
    APPROVAL_REJECTED = "approval_rejected"
    # S10: the Invitee's daily spend cap ran out mid-run.
    DAILY_SPEND_CAP = "daily_spend_cap"


@dataclass(frozen=True)
class Budget:
    """An Agent run's execution budget (design §4.1). Snapshotted onto the run
    when it is submitted, so a configuration change never re-budgets a run
    already in flight, and a resumed run is held to the budget it started
    with. `None` means no limit on that axis."""

    max_steps: int | None = 12
    max_dispatches: int | None = 10
    max_tool_calls_per_task: int | None = 8
    max_parallel_tasks: int = 3
    max_retries_per_task: int = 2
    max_tokens: int | None = 300_000
    wall_clock_seconds: int | None = 900
    # S10: model-call retries the whole run may spend (the model-call policy
    # retries a 429/5xx/timeout; each retry spends one).
    max_model_retries: int = 8
    # S10: the tokens left in the Invitee's daily spend cap when the run was
    # submitted (None: no cap). Converted at the dearer token price, so the
    # run cannot spend past the cap whatever its input/output mix.
    daily_allowance_tokens: int | None = None

    def __post_init__(self) -> None:
        for name in ("max_steps", "max_dispatches", "max_tool_calls_per_task",
                     "max_tokens", "wall_clock_seconds", "daily_allowance_tokens"):
            value = getattr(self, name)
            if value is not None and value < 1:
                raise ValueError(f"budget {name} must be >= 1 or None, got {value}")
        if self.max_parallel_tasks < 1:
            raise ValueError("budget max_parallel_tasks must be >= 1")
        if self.max_retries_per_task < 0:
            raise ValueError("budget max_retries_per_task must be >= 0")
        if self.max_model_retries < 0:
            raise ValueError("budget max_model_retries must be >= 0")

    def as_dict(self) -> dict[str, int | None]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> "Budget":
        known = set(cls.__dataclass_fields__)
        values: dict[str, int | None] = {}
        for key, value in data.items():
            if key not in known:
                continue
            if value is not None and not isinstance(value, int):
                raise ValueError(f"budget {key} must be an integer or null, got {value!r}")
            values[key] = value
        return cls(**values)  # type: ignore[arg-type]

    def narrowed(self, **limits: int | None) -> "Budget":
        """This budget with some axes tightened. A request may lower a limit,
        never raise one past configuration: the tighter of the two wins."""
        changes: dict[str, int | None] = {}
        for key, value in limits.items():
            if value is None:
                continue
            current = getattr(self, key)
            changes[key] = value if current is None else min(current, value)
        return replace(self, **changes)  # type: ignore[arg-type]


@dataclass(frozen=True)
class Usage:
    """What a run has spent so far. Counted by the runtime, never the model."""

    steps: int = 0
    dispatches: int = 0
    tool_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0

    @property
    def tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    def plus(self, **delta: int) -> "Usage":
        return replace(self, **{k: getattr(self, k) + v for k, v in delta.items()})


def budget_stop(
    budget: Budget,
    usage: Usage,
    *,
    started_at: datetime | None,
    now: datetime,
    next_step: str,
    task_tool_calls: int = 0,
) -> StopReason | None:
    """Whether a run may take its next step, or the reason it must stop.

    `next_step` is what the run is about to do: "step" (one more model step),
    "dispatch" (hand a task to a specialist) or "tool" (one more tool call in
    the current Agent task, whose calls so far are `task_tool_calls`).
    Checked before the step, so a limit of N allows exactly N."""
    if (budget.wall_clock_seconds is not None and started_at is not None
            and (now - started_at).total_seconds() >= budget.wall_clock_seconds):
        return StopReason.WALL_CLOCK
    if (budget.daily_allowance_tokens is not None
            and usage.tokens >= budget.daily_allowance_tokens):
        return StopReason.DAILY_SPEND_CAP
    if budget.max_tokens is not None and usage.tokens >= budget.max_tokens:
        return StopReason.MAX_TOKENS
    if next_step == "step":
        if budget.max_steps is not None and usage.steps >= budget.max_steps:
            return StopReason.MAX_STEPS
    elif next_step == "dispatch":
        if budget.max_dispatches is not None and usage.dispatches >= budget.max_dispatches:
            return StopReason.MAX_DISPATCHES
    elif next_step == "tool":
        limit = budget.max_tool_calls_per_task
        if limit is not None and task_tool_calls >= limit:
            return StopReason.MAX_TOOL_CALLS
    else:
        raise ValueError(f"unknown step kind {next_step!r}")
    return None


# --------------------------------------------------------------------------
# Run events (design §8.4). The Invitee's timeline: stages, tool names,
# progress, results and citations -- never the model's private reasoning, and
# never raw tool arguments or results (model output and Report text). UX4
# (#85, ADR-0021) adds bounded, structural summaries of both
# (`tool_argument_summary`, `tool_result_preview`) and a task's bounded title;
# a draft's text is only ever described by its length. Free text from the
# model otherwise appears in one place: the answer, after the answer policy.
# --------------------------------------------------------------------------


class EventType(StrEnum):
    RUN_QUEUED = "run.queued"
    RUN_STARTED = "run.started"
    RUN_RESUMED = "run.resumed"
    RUN_COMPLETED = "run.completed"
    RUN_FAILED = "run.failed"
    RUN_CANCELLED = "run.cancelled"
    RUN_CANCEL_REQUESTED = "run.cancel_requested"
    AGENT_STARTED = "agent.started"
    AGENT_STEP = "agent.step"
    TASK_STARTED = "task.started"
    TASK_COMPLETED = "task.completed"
    TOOL_STARTED = "tool.started"
    TOOL_COMPLETED = "tool.completed"
    EVIDENCE_FOUND = "evidence.found"
    APPROVAL_REQUESTED = "approval.requested"
    APPROVAL_DECIDED = "approval.decided"
    # S7: the supervisor's milestones.
    SCOPE_RESOLVED = "scope.resolved"
    PLAN_CREATED = "plan.created"
    CLAIMS_VERIFIED = "claims.verified"
    # S8: the specialists' milestones.
    EXTRACTION_PLANNED = "extraction.planned"
    FINDINGS_SAVED = "findings.saved"
    REPORT_SAVED = "report.saved"
    # UX3 (#84, ADR-0019): a Conversation's answer, streamed AFTER the answer
    # policy passed it (verified text only), then the stored message.
    ANSWER_DELTA = "answer.delta"
    ANSWER_COMPLETED = "answer.completed"


# Every payload value is a scalar or a flat list of scalars: what an SSE
# client renders, and nothing that could smuggle a model's prose through.
# The one deliberate exception is `answer.delta`'s `text`: a piece of the
# answer AFTER the answer policy passed it (ADR-0012, ADR-0019) -- the same
# text the Conversation stores as the answer message.
_Scalar = str | int | float | bool | None


@dataclass(frozen=True)
class RunEvent:
    type: EventType
    payload: dict[str, _Scalar | list[_Scalar]] = field(default_factory=dict)


def _clean(payload: Mapping[str, object]) -> dict[str, _Scalar | list[_Scalar]]:
    out: dict[str, _Scalar | list[_Scalar]] = {}
    for key, value in payload.items():
        if isinstance(value, list):
            if not all(v is None or isinstance(v, str | int | float | bool) for v in value):
                raise TypeError(f"event field {key!r} must be a flat list of scalars")
            out[key] = list(value)
        elif value is None or isinstance(value, str | int | float | bool):
            out[key] = value
        else:
            raise TypeError(f"event field {key!r} must be a scalar, got {type(value).__name__}")
    return out


def event(event_type: EventType, **payload: object) -> RunEvent:
    return RunEvent(type=event_type, payload=_clean(payload))


def run_finished_event(
    status: RunStatus, *, stop_reason: StopReason | None = None, error: str | None = None,
    citations: int = 0,
) -> RunEvent:
    """The terminal event a run's status maps to."""
    if status in (RunStatus.COMPLETED, RunStatus.COMPLETED_PARTIAL):
        return event(EventType.RUN_COMPLETED, status=status.value,
                     stop_reason=stop_reason.value if stop_reason else None,
                     citations=citations)
    if status is RunStatus.CANCELLED:
        return event(EventType.RUN_CANCELLED)
    if status is RunStatus.FAILED:
        return event(EventType.RUN_FAILED, error=_error_summary(error))
    raise ValueError(f"{status} is not a terminal status")


ERROR_SUMMARY_MAX_CHARS: Final = 300


def _error_summary(error: str | None) -> str | None:
    """A failure's class and first line, bounded: an operator's error string
    can carry a whole traceback, which an event must not."""
    if error is None:
        return None
    first = error.strip().splitlines()[0] if error.strip() else ""
    return first[:ERROR_SUMMARY_MAX_CHARS]


def approval_summary(arguments: Mapping[str, object], max_chars: int = 500) -> str:
    """What an Approval shows the Invitee about the action's arguments: each
    `key=value`, values truncated, the whole bounded. The full validated
    arguments stay on the tool invocation row."""
    parts: list[str] = []
    for key in sorted(arguments):
        value = arguments[key]
        text = value if isinstance(value, str) else repr(value)
        if len(text) > 80:
            text = text[:77] + "..."
        parts.append(f"{key}={text}")
    summary = ", ".join(parts)
    return summary if len(summary) <= max_chars else summary[: max_chars - 3] + "..."


# --------------------------------------------------------------------------
# What the inline activity block shows (UX4, #85, ADR-0021). Each helper turns
# something the runtime already holds into a bounded, single-line string an
# event may carry, so the chat draws a task, a tool call or an Approval from
# its events alone -- no extra round-trip, and a reload rebuilds the same
# block from the persisted events.
# --------------------------------------------------------------------------

TASK_TITLE_MAX_CHARS: Final = 120
TOOL_ARGS_MAX_CHARS: Final = 160
TOOL_PREVIEW_MAX_CHARS: Final = 300
APPROVAL_TEXT_MAX_CHARS: Final = 300
APPROVAL_NOTE_MAX_CHARS: Final = 1000
# A string value longer than this is described ("text, 1,204 chars"), not
# quoted: a preview shows the shape of a result, never the Report's prose.
_PREVIEW_STRING_MAX_CHARS: Final = 40
_ARG_STRING_MAX_CHARS: Final = 48
_PREVIEW_KEYS: Final = 6


def _one_line(text: str) -> str:
    return " ".join(text.split())


def bounded(text: str | None, max_chars: int) -> str | None:
    """`text` on one line, cut to `max_chars` with an ellipsis; None stays None."""
    if text is None:
        return None
    line = _one_line(text)
    return line if len(line) <= max_chars else line[: max_chars - 1].rstrip() + "…"


def task_title(description: str) -> str:
    """An Agent task's title: its description's first line, bounded. The same
    text `GET /agent-runs/{id}/tasks` serves; the event carries it so the
    plan checklist needs no second request."""
    first = description.strip().splitlines()[0] if description.strip() else ""
    return bounded(first, TASK_TITLE_MAX_CHARS) or ""


def _scalar_text(value: object, max_chars: int) -> str:
    if isinstance(value, bool) or value is None:
        return str(value).lower()
    if isinstance(value, int | float):
        return str(value)
    if isinstance(value, str):
        line = _one_line(value)
        return line if len(line) <= max_chars else line[: max_chars - 1] + "…"
    if isinstance(value, list | tuple):
        return f"[{len(value)}]"
    if isinstance(value, Mapping):
        return "{…}"
    return type(value).__name__


def tool_argument_summary(arguments: Mapping[str, object], *, quote_text: bool = True) -> str:
    """A tool call's arguments as one short line: `key=value` in key order, a
    list as its length, the whole bounded. What the row shows next to the
    tool's name; the validated arguments stay on the tool invocation row.

    Arguments are model output, so text is quoted only when it is short (an
    id, a concept, a fiscal year, a search phrase); longer text is shown as
    its length, never cut mid-sentence -- a cut draft could otherwise put an
    unverified figure on screen (ADR-0012). `quote_text=False` describes
    every string that way (a tool whose arguments are a draft, such as the
    Reporting agent's report body)."""
    parts: list[str] = []
    for key in sorted(arguments):
        value = arguments[key]
        if isinstance(value, str) and (not quote_text or len(value) > _ARG_STRING_MAX_CHARS):
            parts.append(f"{key}=({len(value):,} chars)")
        else:
            parts.append(f"{key}={_scalar_text(value, _ARG_STRING_MAX_CHARS)}")
    return bounded(", ".join(parts), TOOL_ARGS_MAX_CHARS) or ""


def tool_result_preview(result: object) -> str:
    """A bounded, structural preview of a tool's result: its error, or its
    top-level fields -- a list as a count, a number or short identifier as
    itself, longer text only as its length. Never the Report's text and
    never model prose."""
    if isinstance(result, Mapping):
        error = result.get("error")
        if error is not None:
            return bounded(f"error: {error}", TOOL_PREVIEW_MAX_CHARS) or ""
        parts: list[str] = []
        keys = sorted(str(k) for k in result)
        for key in keys[:_PREVIEW_KEYS]:
            value = result[key]
            if isinstance(value, list | tuple):
                parts.append(f"{key}: {len(value)} item{'' if len(value) == 1 else 's'}")
            elif isinstance(value, Mapping):
                parts.append(f"{key}: {len(value)} field{'' if len(value) == 1 else 's'}")
            elif isinstance(value, str) and len(value) > _PREVIEW_STRING_MAX_CHARS:
                parts.append(f"{key}: text, {len(value):,} chars")
            else:
                parts.append(f"{key}: {_scalar_text(value, _PREVIEW_STRING_MAX_CHARS)}")
        if len(keys) > _PREVIEW_KEYS:
            parts.append(f"+{len(keys) - _PREVIEW_KEYS} more")
        return bounded("; ".join(parts), TOOL_PREVIEW_MAX_CHARS) or ""
    if isinstance(result, list | tuple):
        return f"{len(result)} item{'' if len(result) == 1 else 's'}"
    if isinstance(result, str) and len(result) > _PREVIEW_STRING_MAX_CHARS:
        return f"text, {len(result):,} chars"
    return _scalar_text(result, _PREVIEW_STRING_MAX_CHARS)


def approval_note(note: str | None) -> str | None:
    """An Invitee's note on a decision: trimmed, None when blank. Longer than
    the bound is refused by the API, not cut."""
    if note is None:
        return None
    stripped = note.strip()
    return stripped or None
