"""What one conversation turn did, read from the public API's bodies.

A turn is posted to `/api/v1/conversations/{id}/messages`; its answer is the
`ask` job's result body (answer, citations, tool trace, outcome kind, scope,
verified claims); `GET /api/v1/agent-runs/{run_id}` adds the supervisor's
intent, the run's status, its conversation, usage and correlation id; its
`/tasks` add the specialists the plan used. `observation_from_bodies` turns
those bodies into a `TurnObservation`, the only thing the scorer reads.

An observation is also what the run journal stores, so a report can be
re-scored offline (`eval_user_scenarios.py report`) without asking again.
It keeps what scoring and failure analysis need and no more: the answer
text, citation locations, tool NAMES (not their results -- those are
document content), the resolved scope, the verified claims' keys and
values, usage and timing.

EXECUTION ERRORS ARE NOT WRONG ANSWERS
--------------------------------------
A turn that never produced an answer (the request failed, the job failed,
the run timed out) carries `error` and `error_kind`:

    infrastructure   the API refused or was unreachable, the job failed
                     without a failed run behind it, or the turn timed out
    orchestration    the agent run itself failed (its `error` is the reason)

The scorer reports such a turn as an execution error, never as a wrong
financial answer.

Pure (`domain` law): no I/O.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping, Sequence
from typing import Literal

from fdi.modules.evaluation.domain.answer_scoring import Citation
from fdi.modules.evaluation.domain.ask_result import ask_citation, tool_names
from fdi.modules.evaluation.domain.cost import ItemUsage

ErrorKind = Literal["infrastructure", "orchestration"]


@dataclasses.dataclass(frozen=True)
class ObservedClaim:
    """A verified claim's comparable key and value, for cross-turn
    consistency. `value` is the claim's printed value as given."""

    concept: str | None
    fiscal_year: str | None
    basis: str | None
    value: str | None
    unit: str | None
    text: str


@dataclasses.dataclass(frozen=True)
class TurnObservation:
    turn_id: int
    error: str | None = None
    error_kind: ErrorKind | None = None
    answer: str | None = None
    response_kind: str | None = None
    intent: str | None = None
    scope_companies: tuple[str, ...] = ()
    # How many Companies the scope resolved (`scope_companies` holds each
    # one's name AND id, so its length is not this).
    scope_company_count: int = 0
    scope_fiscal_years: tuple[str, ...] = ()
    scope_basis: str | None = None
    conversation_id: str | None = None
    citations: tuple[Citation, ...] = ()
    tool_trace: tuple[str, ...] = ()
    tool_errors: int = 0
    specialists: tuple[str, ...] = ()
    claims: tuple[ObservedClaim, ...] = ()
    not_verified: int = 0
    run_status: str | None = None
    stop_reason: str | None = None
    latency_s: float = 0.0
    usage: ItemUsage | None = None
    tool_calls: int | None = None
    job_id: str | None = None
    run_id: str | None = None
    correlation_id: str | None = None

    @property
    def executed(self) -> bool:
        return self.error is None and self.answer is not None


def failed_turn(turn_id: int, error: str, kind: ErrorKind, **known: object) -> TurnObservation:
    """A turn that produced no answer; `known` keeps what was learned (job,
    run, correlation ids, latency) for tracing the failure."""
    return TurnObservation(turn_id=turn_id, error=error, error_kind=kind, **known)  # type: ignore[arg-type]


def _str(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _list(value: object) -> list[object]:
    return list(value) if isinstance(value, (list, tuple)) else []


def _map(value: object) -> Mapping[str, object]:
    return value if isinstance(value, Mapping) else {}


def _scope_companies(scope: Mapping[str, object]) -> tuple[str, ...]:
    """Every Company the scope resolved, as `name` and `company_id` strings
    (issuer aliases are matched against both)."""
    out: list[str] = []
    for c in _list(scope.get("companies")):
        if isinstance(c, Mapping):
            out += [s for s in (_str(c.get("name")), _str(c.get("company_id"))) if s]
    for cid in _list(scope.get("company_ids")):
        if isinstance(cid, str) and cid not in out:
            out.append(cid)
    name = _str(scope.get("company_name"))
    if name and name not in out:
        out.append(name)
    return tuple(out)


def _claim(raw: Mapping[str, object]) -> ObservedClaim:
    value = raw.get("value")
    return ObservedClaim(
        concept=_str(raw.get("concept")), fiscal_year=_str(raw.get("fiscal_year")),
        basis=_str(raw.get("basis")),
        value=str(value) if isinstance(value, (str, int, float)) and not isinstance(value, bool)
        else None,
        unit=_str(raw.get("unit")), text=str(raw.get("text") or ""),
    )


def observation_from_bodies(
    turn_id: int,
    *,
    job_result: Mapping[str, object],
    agent_run: Mapping[str, object] | None,
    tasks: Sequence[Mapping[str, object]] = (),
    latency_s: float,
    usage: ItemUsage | None,
    job_id: str | None,
    run_id: str | None,
    correlation_id: str | None,
) -> TurnObservation:
    """A turn whose job succeeded. A result body without answer text is an
    infrastructure error (the job claims success but carries nothing)."""
    run = agent_run or {}
    known: dict[str, object] = {
        "latency_s": latency_s, "usage": usage, "job_id": job_id, "run_id": run_id,
        "correlation_id": _str(run.get("correlation_id")) or correlation_id,
        "run_status": _str(run.get("status")), "conversation_id": _str(run.get("conversation_id")),
    }
    answer = job_result.get("answer")
    if not isinstance(answer, str):
        return failed_turn(turn_id, "the job succeeded but its result carries no answer text",
                           "infrastructure", **known)
    scope = job_result.get("scope")
    scope = scope if isinstance(scope, Mapping) else {}
    years = tuple(y for y in _list(scope.get("fiscal_years")) if isinstance(y, str))
    trace = _list(job_result.get("tool_trace"))
    run_usage = run.get("usage")
    tool_calls = run_usage.get("tool_calls") if isinstance(run_usage, Mapping) else None
    return TurnObservation(
        turn_id=turn_id, answer=answer,
        response_kind=_str(job_result.get("kind")) or "answer",
        # The supervisor records its intent in the run's `result`; the
        # run's own `intent` column is only set for runs submitted with one.
        intent=_str(_map(run.get("result")).get("intent")) or _str(run.get("intent")),
        scope_companies=_scope_companies(scope),
        scope_company_count=len(_list(scope.get("companies")))
        or len(_list(scope.get("company_ids"))),
        scope_fiscal_years=years,
        scope_basis=_str(scope.get("basis")),
        citations=tuple(ask_citation(c) for c in _list(job_result.get("citations"))
                        if isinstance(c, Mapping)),
        tool_trace=tool_names(trace),
        tool_errors=sum(1 for e in trace if isinstance(e, Mapping) and e.get("error")),
        specialists=tuple(dict.fromkeys(
            str(t["specialist"]) for t in tasks
            if isinstance(t, Mapping) and isinstance(t.get("specialist"), str))),
        claims=tuple(_claim(c) for c in _list(job_result.get("claims")) if isinstance(c, Mapping)),
        not_verified=len(_list(job_result.get("not_verified"))),
        stop_reason=_str(run.get("stop_reason")),
        tool_calls=tool_calls if isinstance(tool_calls, int) else None,
        **known,  # type: ignore[arg-type]
    )


# --------------------------------------------------------------------------
# Journal (de)serialisation: plain JSON, nothing a stranger could not read.
# --------------------------------------------------------------------------


def observation_to_json(o: TurnObservation) -> dict[str, object]:
    body = dataclasses.asdict(o)
    body["citations"] = [dataclasses.asdict(c) for c in o.citations]
    body["claims"] = [dataclasses.asdict(c) for c in o.claims]
    body["usage"] = dataclasses.asdict(o.usage) if o.usage is not None else None
    return body


def observation_from_json(body: Mapping[str, object]) -> TurnObservation:
    """The inverse of `observation_to_json`. Unknown keys are ignored, so an
    older journal still reads."""
    fields = {f.name for f in dataclasses.fields(TurnObservation)}
    data = {k: v for k, v in body.items() if k in fields}
    data["citations"] = tuple(Citation(**c) for c in _list(body.get("citations"))
                              if isinstance(c, Mapping))
    data["claims"] = tuple(ObservedClaim(**c) for c in _list(body.get("claims"))
                           if isinstance(c, Mapping))
    usage = body.get("usage")
    data["usage"] = ItemUsage(**usage) if isinstance(usage, Mapping) else None
    for key in ("scope_companies", "scope_fiscal_years", "tool_trace", "specialists"):
        data[key] = tuple(str(x) for x in _list(body.get(key)))
    return TurnObservation(**data)  # type: ignore[arg-type]
