"""The supervisor graph's names and limits, and its checkpointed state (the
`State` section split out of the graph module): the graph and specialist names and
usage sources, the round and task limits, the stop sets, the state coercers and
the `TaskState` / `SupervisorState` shapes LangGraph checkpoints."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final, TypedDict

import openai

from fdi.modules.agents import (
    ANALYTICS,
    COMPARISON,
    EXTRACTION,
    REPORTING,
    RESEARCH,
    RunCancelled,
)
from fdi.modules.agents.domain.runtime import StopReason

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

# The most Company names read from one turn, and from a question merged from
# several (#139): a name there may stand beside the ones it replaced.
MAX_NAMES: Final = 3
MAX_MERGED_NAMES: Final = 6

# A task's iteration cap above its tool budget: room to report findings.
FINISH_ITERATIONS: Final = 2

# Tool-call steps of a deferred reporting task (never collide with planned
# tasks' ordinal * 1000 + iteration).
REPORT_STEP: Final = 900_000

_TRANSIENT: Final = (openai.APIConnectionError, openai.APITimeoutError, openai.RateLimitError,
                     openai.InternalServerError, ConnectionError, TimeoutError)

# Stops after which no model may be called again in this run.
HARD_STOPS: Final = frozenset({StopReason.MAX_TOKENS.value, StopReason.WALL_CLOCK.value,
                               StopReason.DAILY_SPEND_CAP.value})

# Stops that end the research (UX4, #85): the hard ones, and the Invitee
# rejecting an Approval. Unlike a hard stop, a rejection still lets the writer
# answer from what was verified.
ENDING_STOPS: Final = HARD_STOPS | {StopReason.APPROVAL_REJECTED.value}


@dataclass(frozen=True)
class Called:
    """How one tool call went: waiting on an Approval, or rejected."""

    awaiting: str | None = None
    rejected: bool = False


def as_list(value: object) -> list[Any]:
    return list(value) if isinstance(value, list | tuple) else []


def as_int(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def as_map(value: object) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def retry_on(exc: Exception) -> bool:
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
    # What the run is about: the request as typed, or -- when it answers or
    # corrects earlier turns -- the one question they make together (#139),
    # with how it was merged in `turn` (`supervisor.question.Turn`).
    question: str
    turn: dict[str, Any]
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
