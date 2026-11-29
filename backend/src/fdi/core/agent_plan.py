"""The supervisor's pure rules (S7, ADR-0011): intents, plan validation and
scheduling, and conversation memory. No I/O, no model, no LangGraph.

A **plan** is data: Agent tasks, each for one registered specialist, with
dependencies on other tasks of the same plan. The model proposes it; this
module decides whether it may run (`validate_plan`) and in what order
(`ready`): a task runs once every task it depends on has completed, at most
`max_parallel` at a time, and the whole plan within the run's dispatch budget.
"""

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Final


class Intent(StrEnum):
    LOOKUP = "lookup"
    INVESTIGATION = "investigation"
    OUT_OF_SCOPE = "out_of_scope"
    NEEDS_CLARIFICATION = "needs_clarification"


@dataclass(frozen=True)
class PlannedTask:
    key: str
    specialist: str
    description: str
    depends_on: tuple[str, ...] = ()


class PlanError(ValueError):
    pass


MAX_TASK_DESCRIPTION: Final = 1_000


def validate_plan(
    tasks: Sequence[PlannedTask], *, specialists: Iterable[str], max_tasks: int
) -> list[PlannedTask]:
    """The plan as given, if it may run; `PlanError` naming the first fault
    otherwise. A plan needs at least one task, only registered specialists,
    unique keys, dependencies inside the plan, no cycle, and no more tasks
    than the dispatch budget allows."""
    known = set(specialists)
    if not tasks:
        raise PlanError("a plan needs at least one task")
    if len(tasks) > max_tasks:
        raise PlanError(f"{len(tasks)} tasks exceed the dispatch budget of {max_tasks}")
    keys = [t.key for t in tasks]
    if len(set(keys)) != len(keys):
        raise PlanError("task keys must be unique")
    for t in tasks:
        if t.specialist not in known:
            raise PlanError(f"no specialist {t.specialist!r} is registered")
        if not t.description.strip() or len(t.description) > MAX_TASK_DESCRIPTION:
            raise PlanError(f"task {t.key!r} needs a description of at most "
                            f"{MAX_TASK_DESCRIPTION} characters")
        for d in t.depends_on:
            if d not in keys:
                raise PlanError(f"task {t.key!r} depends on unknown task {d!r}")
            if d == t.key:
                raise PlanError(f"task {t.key!r} depends on itself")
    _topological(tasks)
    return list(tasks)


def _topological(tasks: Sequence[PlannedTask]) -> list[str]:
    deps = {t.key: set(t.depends_on) for t in tasks}
    order: list[str] = []
    while deps:
        free = sorted(k for k, d in deps.items() if not d)
        if not free:
            raise PlanError("the plan's dependencies form a cycle")
        for k in free:
            order.append(k)
            del deps[k]
        for d in deps.values():
            d.difference_update(free)
    return order


def ready(tasks: Sequence[PlannedTask], *, done: Iterable[str], running: Iterable[str] = (),
          max_parallel: int) -> list[PlannedTask]:
    """The tasks that may start now: not started, every dependency done, and
    no more than `max_parallel` running at once (plan order kept)."""
    finished, active = set(done), set(running)
    slots = max(max_parallel - len(active), 0)
    out = [t for t in tasks if t.key not in finished and t.key not in active
           and set(t.depends_on) <= finished]
    return out[:slots]


def single_task_plan(question: str, specialist: str = "research") -> list[PlannedTask]:
    """The lookup fast path: one research task, the question itself."""
    return [PlannedTask(key="t1", specialist=specialist,
                        description=question[:MAX_TASK_DESCRIPTION])]


def plan_from_body(body: object) -> list[PlannedTask]:
    """A model's proposed plan ({"tasks": [{key, specialist, description,
    depends_on}]}) as PlannedTasks; malformed entries are dropped, so
    `validate_plan` judges what is left."""
    raw = body.get("tasks") if isinstance(body, Mapping) else None
    out: list[PlannedTask] = []
    if not isinstance(raw, list):
        return out
    for i, t in enumerate(raw, 1):
        if not isinstance(t, Mapping):
            continue
        deps = t.get("depends_on")
        out.append(PlannedTask(
            key=str(t.get("key") or f"t{i}"),
            specialist=str(t.get("specialist") or "research"),
            description=str(t.get("description") or "").strip(),
            depends_on=tuple(str(d) for d in deps) if isinstance(deps, list) else (),
        ))
    return out


# --------------------------------------------------------------------------
# Conversation memory (design §5.4)
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class MemoryMessage:
    role: str
    text: str


@dataclass(frozen=True)
class Memory:
    """What a follow-up run knows of its Conversation: the last few messages,
    and the VERIFIED Claims earlier runs established (with their Evidence
    ids) -- never another run's checkpoints, never embeddings of chat."""

    messages: tuple[MemoryMessage, ...] = ()
    verified_claims: tuple[Mapping[str, object], ...] = field(default_factory=tuple)

    def body(self) -> dict[str, object]:
        return {
            "messages": [{"role": m.role, "text": m.text} for m in self.messages],
            "verified_claims": [dict(c) for c in self.verified_claims],
        }


MAX_MEMORY_MESSAGES: Final = 6
MAX_MEMORY_CLAIMS: Final = 40
MAX_MESSAGE_CHARS: Final = 2_000


def assemble_memory(
    messages: Sequence[tuple[str, str, Sequence[Mapping[str, object]]]],
    *, max_messages: int = MAX_MEMORY_MESSAGES, max_claims: int = MAX_MEMORY_CLAIMS,
) -> Memory:
    """`messages` oldest first, as (role, text, claims). Keeps the last
    `max_messages` messages (each clipped) and the most recent `max_claims`
    verified Claims across all of them, each Claim once."""
    recent = messages[-max_messages:] if max_messages else []
    kept = tuple(MemoryMessage(role, text[:MAX_MESSAGE_CHARS]) for role, text, _ in recent)
    seen: set[tuple[object, ...]] = set()
    claims: list[Mapping[str, object]] = []
    for _role, _text, msg_claims in reversed(messages):
        for c in msg_claims:
            if c.get("status") != "verified":
                continue
            key = (c.get("text"), c.get("value"), c.get("fiscal_year"), c.get("basis"))
            if key in seen:
                continue
            seen.add(key)
            claims.append({k: c.get(k) for k in (
                "text", "kind", "company_id", "concept", "metric", "fiscal_year", "basis",
                "value", "unit", "evidence_ids")})
            if len(claims) >= max_claims:
                break
        if len(claims) >= max_claims:
            break
    return Memory(messages=kept, verified_claims=tuple(reversed(claims)))


# --------------------------------------------------------------------------
# Structured replies
# --------------------------------------------------------------------------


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
