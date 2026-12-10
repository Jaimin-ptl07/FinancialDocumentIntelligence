"""The agent runtime's pure rules (fdi.modules.agents.domain.runtime, S6): budgets, Run
event payloads, Approval summaries."""

from datetime import UTC, datetime, timedelta

import pytest

from fdi.modules.agents.domain.runtime import (
    Budget,
    EventType,
    RunStatus,
    StopReason,
    Usage,
    WriteClass,
    approval_summary,
    budget_stop,
    event,
    needs_approval,
    run_finished_event,
)

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
NOTHING_SPENT = Usage()


def _stop(budget: Budget, usage: Usage = NOTHING_SPENT, *, started: datetime | None = NOW,
          step: str = "step", task_tool_calls: int = 0) -> StopReason | None:
    return budget_stop(budget, usage, started_at=started, now=NOW, next_step=step,
                       task_tool_calls=task_tool_calls)


def test_the_design_defaults_are_the_budget() -> None:
    b = Budget()
    assert (b.max_steps, b.max_dispatches, b.max_tool_calls_per_task, b.max_parallel_tasks,
            b.max_retries_per_task) == (12, 10, 8, 3, 2)


@pytest.mark.parametrize(("limit", "used", "expected"), [
    (3, 2, None), (3, 3, StopReason.MAX_STEPS), (None, 10_000, None),
])
def test_a_limit_of_n_allows_exactly_n_steps(limit, used, expected) -> None:
    assert _stop(Budget(max_steps=limit), Usage(steps=used)) is expected


def test_each_axis_is_checked_for_its_own_step_kind() -> None:
    b = Budget(max_steps=1, max_dispatches=1, max_tool_calls_per_task=1)
    spent = Usage(steps=1, dispatches=1)
    assert _stop(b, spent, step="step") is StopReason.MAX_STEPS
    assert _stop(b, spent, step="dispatch") is StopReason.MAX_DISPATCHES
    assert _stop(b, spent, step="tool", task_tool_calls=0) is None
    assert _stop(b, spent, step="tool", task_tool_calls=1) is StopReason.MAX_TOOL_CALLS


def test_tokens_and_wall_clock_stop_every_kind_of_step() -> None:
    b = Budget(max_tokens=100, wall_clock_seconds=60)
    for step in ("step", "dispatch", "tool"):
        assert _stop(b, Usage(input_tokens=60, output_tokens=40), step=step) \
            is StopReason.MAX_TOKENS
        assert _stop(b, started=NOW - timedelta(seconds=61), step=step) is StopReason.WALL_CLOCK
    assert _stop(b, started=None) is None  # not started: no clock yet


def test_an_unknown_step_kind_is_a_bug() -> None:
    with pytest.raises(ValueError):
        _stop(Budget(), step="nap")


def test_a_request_may_lower_a_limit_never_raise_it() -> None:
    b = Budget(max_steps=12)
    assert b.narrowed(max_steps=5).max_steps == 5
    assert b.narrowed(max_steps=50).max_steps == 12
    assert b.narrowed(max_steps=None).max_steps == 12
    assert Budget(max_steps=None).narrowed(max_steps=7).max_steps == 7


def test_a_budget_round_trips_through_its_snapshot() -> None:
    b = Budget(max_steps=4, max_tokens=None)
    assert Budget.from_dict(b.as_dict()) == b
    assert Budget.from_dict({"max_steps": 4, "something_new": 1}).max_steps == 4
    with pytest.raises(ValueError):
        Budget.from_dict({"max_steps": "4"})


@pytest.mark.parametrize("bad", [{"max_steps": 0}, {"max_parallel_tasks": 0},
                                 {"max_retries_per_task": -1}])
def test_a_budget_must_allow_something(bad) -> None:
    with pytest.raises(ValueError):
        Budget(**bad)


def test_only_a_consequential_write_needs_an_approval() -> None:
    assert [needs_approval(w) for w in WriteClass] == [False, False, True]


def test_event_payloads_are_flat_scalars() -> None:
    ev = event(EventType.TOOL_COMPLETED, tool="search", ok=True, ms=12, tags=["a", 1])
    assert ev.payload == {"tool": "search", "ok": True, "ms": 12, "tags": ["a", 1]}
    with pytest.raises(TypeError):
        event(EventType.TOOL_COMPLETED, arguments={"query": "model text"})
    with pytest.raises(TypeError):
        event(EventType.TOOL_COMPLETED, nested=[{"x": 1}])


def test_each_terminal_status_has_its_event() -> None:
    assert run_finished_event(RunStatus.COMPLETED, citations=3).payload == {
        "status": "completed", "stop_reason": None, "citations": 3}
    partial = run_finished_event(RunStatus.COMPLETED_PARTIAL, stop_reason=StopReason.MAX_TOKENS)
    assert partial.type is EventType.RUN_COMPLETED
    assert partial.payload["stop_reason"] == "max_tokens"
    assert run_finished_event(RunStatus.CANCELLED).type is EventType.RUN_CANCELLED
    with pytest.raises(ValueError):
        run_finished_event(RunStatus.RUNNING)


def test_a_failure_event_carries_one_bounded_line_not_a_traceback() -> None:
    error = "ValueError: boom\n" + "Traceback (most recent call last):\n" * 50
    payload = run_finished_event(RunStatus.FAILED, error=error).payload
    assert payload == {"error": "ValueError: boom"}
    long = run_finished_event(RunStatus.FAILED, error="x" * 1000).payload["error"]
    assert isinstance(long, str) and len(long) == 300


def test_an_approval_summary_is_bounded_and_ordered() -> None:
    assert approval_summary({"b": 2, "a": "x"}) == "a=x, b=2"
    long = approval_summary({"text": "y" * 500})
    assert long.endswith("...") and len(long) < 100
    many = approval_summary({f"k{i:03}": "v" * 70 for i in range(50)}, max_chars=200)
    assert len(many) == 200
