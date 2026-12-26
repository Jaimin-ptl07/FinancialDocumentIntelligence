"""`RunContext.guard` only reads. It used to renew the lease in a transaction
of its own, one of three commits around every tool call, right before
`tool.started` renewed it again (measured 2026-12-24: ~110 ms per call)."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from fdi.modules.agents.domain.runtime import Budget, StopReason
from fdi.modules.agents.models import AgentRunRow
from fdi.modules.agents.runtime.execution import RunContext
from fdi.modules.agents.runtime.specs import RunCancelled
from fdi.modules.jobs import LeaseLost
from tests.integration.agents.runtime.conftest import FakeAgentClient, submit_run

pytestmark = pytest.mark.integration


@pytest.fixture
async def held(session_factory, make_runtime, user_id):  # type: ignore[no-untyped-def]
    """A run held under lease `mine`, last heard from a minute ago."""
    service = make_runtime(FakeAgentClient([]))
    run_id = await submit_run(session_factory, user_id, "q")
    async with session_factory() as s:
        await s.execute(text(
            "UPDATE agent_run SET status = 'running', lease_token = 'mine', "
            "started_at = now(), heartbeat_at = now() - interval '60 seconds' "
            "WHERE id = :id"), {"id": run_id})
        await s.commit()
        run = await s.get(AgentRunRow, run_id)
    yield service._deps, run
    # The database is shared: left running, this run would go stale and be
    # swept by a later test.
    await _set(session_factory, run_id, "status = 'cancelled', lease_token = NULL, "
                                        "heartbeat_at = NULL")


async def _set(session_factory, run_id: str, assignment: str) -> None:  # type: ignore[no-untyped-def]
    async with session_factory() as s:
        await s.execute(text(f"UPDATE agent_run SET {assignment} WHERE id = :id"), {"id": run_id})
        await s.commit()


async def _heartbeat(session_factory, run_id: str) -> datetime:  # type: ignore[no-untyped-def]
    async with session_factory() as s:
        return (await s.execute(text("SELECT heartbeat_at FROM agent_run WHERE id = :id"),
                                {"id": run_id})).scalar_one()


async def test_a_guard_writes_nothing_and_the_next_event_renews(session_factory, held) -> None:
    deps, run = held
    ctx = RunContext(deps, run, "mine", None)
    before = await _heartbeat(session_factory, run.id)
    assert await ctx.guard("tool") is None
    assert await _heartbeat(session_factory, run.id) == before
    await ctx.emit()
    assert await _heartbeat(session_factory, run.id) > before
    assert datetime.now(UTC) - before > timedelta(seconds=50)


async def test_a_guard_still_stops_a_worker_that_lost_the_run(session_factory, held) -> None:
    deps, run = held
    with pytest.raises(LeaseLost):
        await RunContext(deps, run, "someone-else", None).guard("tool")
    await _set(session_factory, run.id, "status = 'cancelled'")
    with pytest.raises(LeaseLost):
        await RunContext(deps, run, "mine", None).guard("tool")


async def test_a_guard_still_sees_a_cancel_and_a_spent_budget(session_factory, held) -> None:
    deps, run = held
    ctx = RunContext(deps, run, "mine", None)
    ctx.budget = Budget(max_steps=12, max_dispatches=10, max_tool_calls_per_task=8,
                        max_tokens=100, wall_clock_seconds=900)
    await _set(session_factory, run.id, "input_tokens = 200")
    assert await ctx.guard("tool") is StopReason.MAX_TOKENS
    await _set(session_factory, run.id, "cancel_requested_at = now()")
    with pytest.raises(RunCancelled):
        await ctx.guard("tool")
