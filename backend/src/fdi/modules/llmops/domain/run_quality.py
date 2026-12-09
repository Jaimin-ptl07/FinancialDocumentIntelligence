"""Run-quality scores (LLM observability O5, spec docs/superpowers/specs/
2026-12-02-llm-observability-design.md §5.8): deterministic -- no model --
numbers that make an Agent run's misbehaviour filterable and chartable. A
research task that called no tool, findings that came back as prose and
were dropped, a task the budget cut short while the run still says
`completed`: each becomes a score on the run (`agent_run.result["quality"]`)
and on its Langfuse trace.

The names and data types match `fdi.modules.agents.infrastructure.langfuse_api.SCORE_CONFIGS`
(the score configs `fdi-agent setup-langfuse` creates).

Pure (`fdi.core` law): no I/O, no clock, no tracing.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final, Literal

DataType = Literal["NUMERIC", "BOOLEAN", "CATEGORICAL"]

# The specialists whose tasks look things up. A task of one of these that
# finished without a single tool call answered from the model's own memory.
LOOKUP_SPECIALISTS: Final = frozenset({"research", "extraction", "analytics", "comparison"})
OUTCOME_KINDS: Final = frozenset({"answer", "clarification", "refusal"})
NO_STOP: Final = "none"
COMPLETED: Final = "completed"


@dataclass(frozen=True)
class Score:
    """One score. `value` None: not applicable (e.g. `verified_ratio` of a
    run with no claims) -- stored, never pushed."""

    name: str
    value: float | str | None
    data_type: DataType

    def body(self) -> dict[str, object]:
        return {"name": self.name, "value": self.value, "data_type": self.data_type}


@dataclass(frozen=True)
class TaskFacts:
    """What the scores need of one Agent task: who ran it, how it ended, how
    many tools it called, and what its last turn did (from the graph state)."""

    specialist: str
    status: str
    tool_calls: int
    truncated: bool = False
    json_dropped: bool = False


def scores(result: Mapping[str, object], tasks: Sequence[TaskFacts],
           invocations: Sequence[str], *, stop_reason: str | None = None) -> list[Score]:
    """The run's quality scores. `result` is the run's result (its claims,
    `kind` and `policy_replaced`); `invocations` the status of each tool
    call it made; `stop_reason` why it stopped early, if it did."""
    claims = [c for c in _list(result.get("claims")) if isinstance(c, Mapping)]
    verified = sum(1 for c in claims if c.get("status") == "verified")
    kind = result.get("kind")
    lookups = [t for t in tasks if t.specialist in LOOKUP_SPECIALISTS]
    return [
        Score("verified_ratio", verified / len(claims) if claims else None, "NUMERIC"),
        Score("claims_total", float(len(claims)), "NUMERIC"),
        Score("policy_replaced", _bool(result.get("policy_replaced")), "BOOLEAN"),
        Score("zero_tool_tasks", float(sum(
            1 for t in lookups if t.status == COMPLETED and t.tool_calls == 0)), "NUMERIC"),
        Score("json_dropped", float(sum(1 for t in lookups if t.json_dropped)), "NUMERIC"),
        Score("budget_truncated", _bool(any(t.truncated for t in tasks)), "BOOLEAN"),
        Score("stop_reason", stop_reason or NO_STOP, "CATEGORICAL"),
        Score("outcome_kind", str(kind) if kind in OUTCOME_KINDS else None, "CATEGORICAL"),
        Score("tool_failures", float(sum(1 for s in invocations if s != COMPLETED)),
              "NUMERIC"),
    ]


def as_record(found: Sequence[Score]) -> dict[str, float | str | None]:
    """The scores as stored on `agent_run.result["quality"]`: name -> value
    (booleans as 1.0 / 0.0, as Langfuse takes them)."""
    return {s.name: s.value for s in found}


def _bool(value: object) -> float:
    return 1.0 if value else 0.0


def _list(value: object) -> list[object]:
    return list(value) if isinstance(value, list | tuple) else []
