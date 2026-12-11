"""Operating the agent system against Postgres (S10, stories 12-14): the alert
conditions, the alert sink's grouping and cooldown, activity retention, the
spend views, and the runbook's fail-a-stuck-run action."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from fdi.modules.agents.domain.runtime import RunStatus
from fdi.modules.agents.models import AgentTaskRow
from fdi.modules.agents.runtime.ops import (
    DAILY_SPEND,
    ERROR_RATE,
    LLM_FAILURE_RATE,
    LLM_REGISTRY_CODE_DRAFTS,
    LLM_RETRY_RATE,
    OUTBOX_BACKLOG,
    POLICY_REPLACED_RATE,
    STUCK_RUN,
    ZERO_TOOL_RESEARCH,
    AlertSink,
    AlertThresholds,
    check_alerts,
    spend_report,
    summarise_activity,
)
from fdi.modules.agents.runtime.runs import fail_stuck_run
from fdi.modules.llmops.repository import LlmRegistryRepository
from fdi.modules.usage import SpendCap
from tests.integration.agents.runtime.conftest import event_types, new_user, run_row, submit_run
from tests.integration.agents.runtime.hardening_support import seed_spend

pytestmark = pytest.mark.integration

PRICES = SpendCap(cap_inr=0, input_usd_per_mtok=2.5, output_usd_per_mtok=10.0, usd_to_inr=95.0)
# Thresholds nothing else in the shared test database can trip by accident.
QUIET = AlertThresholds(lease_seconds=60, stuck_run_heartbeats=2, outbox_backlog=10**9,
                        outbox_age_seconds=10**9, error_rate=1.0, error_rate_min_runs=10**9,
                        daily_spend_inr=0)


async def _sql(session_factory, sql: str, **params: object) -> None:  # type: ignore[no-untyped-def]
    async with session_factory() as s:
        await s.execute(text(sql), params)
        await s.commit()


async def _alerts(session_factory, thresholds: AlertThresholds):  # type: ignore[no-untyped-def]
    async with session_factory() as s:
        return {a.kind: a for a in await check_alerts(s, thresholds, PRICES)}


async def _alerts_over_only(session_factory, thresholds: AlertThresholds,  # type: ignore[no-untyped-def]
                            run_ids: list[str]):
    """`check_alerts` as if `run_ids` were the only Agent runs that finished
    in the error-rate window (#110).

    The error rate is fleet-wide: it counts every run in the shared test
    database that finished in the window, so runs other test files leave
    behind (test_failure_matrix.py's completed ones) dilute it. In ONE
    transaction this moves every other run's finish out of the window, checks,
    then rolls back -- nothing it changes outlives the check.
    """
    async with session_factory() as s:
        await s.execute(text(
            "UPDATE agent_run SET finished_at = finished_at - make_interval(days => 1) - "
            "make_interval(mins => :w) WHERE finished_at >= now() - make_interval(mins => :w) "
            "AND NOT (id = ANY(:ids))"), {"w": thresholds.error_window_minutes, "ids": run_ids})
        alerts = {a.kind: a for a in await check_alerts(s, thresholds, PRICES)}
        await s.rollback()
        return alerts


async def test_a_running_run_with_no_recent_event_is_stuck(session_factory, user_id) -> None:
    run_id = await submit_run(session_factory, user_id, "stuck?")
    await _sql(session_factory, "UPDATE agent_run SET status = 'running', started_at = now() "
               "WHERE id = :id", id=run_id)
    assert STUCK_RUN not in await _alerts(session_factory, QUIET) or \
        run_id not in str((await _alerts(session_factory, QUIET))[STUCK_RUN].details)
    await _sql(session_factory, "UPDATE agent_event SET created_at = now() - interval "
               "'10 minutes' WHERE run_id = :id", id=run_id)
    alert = (await _alerts(session_factory, QUIET))[STUCK_RUN]
    assert run_id in str(alert.details["run_ids"])
    await _sql(session_factory, "UPDATE agent_run SET status = 'cancelled' WHERE id = :id",
               id=run_id)


async def test_an_outbox_backlog_and_a_failing_fleet_and_high_spend_alert(
    session_factory, user_id
) -> None:
    await _sql(session_factory,
               "INSERT INTO outbox_event (id, topic, payload, created_at, attempts, available_at)"
               " VALUES (:id, 'agent_run', '{}'::jsonb, now() - interval '1 hour', 0, now())",
               id=str(uuid.uuid4()))
    runs = []
    for status in ("failed", "failed", "completed"):
        rid = await submit_run(session_factory, user_id, "x")
        await _sql(session_factory, "UPDATE agent_run SET status = :s, finished_at = now() "
                   "WHERE id = :id", s=status, id=rid)
        runs.append(rid)
    await seed_spend(session_factory, user_id, input_tokens=0, output_tokens=1_000_000)
    alerts = await _alerts_over_only(session_factory, AlertThresholds(
        lease_seconds=60, outbox_backlog=10**9, outbox_age_seconds=600, error_rate=0.5,
        error_rate_min_runs=3, daily_spend_inr=900.0), runs)
    assert alerts[OUTBOX_BACKLOG].details["oldest_age_seconds"] >= 3600
    assert alerts[ERROR_RATE].value >= 0.5
    assert alerts[DAILY_SPEND].value >= 950.0
    await _sql(session_factory, "UPDATE outbox_event SET published_at = now() "
               "WHERE published_at IS NULL")


def test_the_sink_groups_by_kind_and_waits_out_its_cooldown(monkeypatch) -> None:
    import sentry_sdk

    from fdi.modules.agents.runtime.ops import Alert

    sent: list[str] = []
    monkeypatch.setattr(sentry_sdk, "capture_message", lambda msg, level: sent.append(msg))
    now = [0.0]
    sink = AlertSink(cooldown_seconds=600, clock=lambda: now[0])
    stuck = Alert(STUCK_RUN, "1 stuck", 1, 0)
    assert sink.emit([stuck, Alert(OUTBOX_BACKLOG, "backlog", 5, 1)]) != []
    assert sink.emit([stuck]) == []  # still in cooldown
    now[0] = 601.0
    assert sink.emit([stuck]) == [stuck]
    assert sent == ["[stuck_run] 1 stuck", "[outbox_backlog] backlog", "[stuck_run] 1 stuck"]


async def test_activity_past_retention_is_summarised_then_deleted(
    session_factory, user_id
) -> None:
    old = await submit_run(session_factory, user_id, "old")
    resumable = await submit_run(session_factory, user_id, "still resumable")
    await _sql(session_factory,
               "INSERT INTO agent_tool_invocation (id, run_id, step, ordinal, tool_call_id, tool,"
               " write_class, arguments, status, result, evidence_count, duration_ms) VALUES"
               " (:id, :r, 0, 0, 'c1', 'search', 'read_only', '{}'::jsonb, 'completed',"
               " '{}'::json, 2, 5)", id=str(uuid.uuid4()), r=old)
    await _sql(session_factory, "UPDATE agent_run SET status = 'completed', finished_at = now()"
               " - interval '200 days', checkpoint_purged_at = now() WHERE id = :id", id=old)
    await _sql(session_factory, "UPDATE agent_run SET status = 'failed', finished_at = now()"
               " - interval '200 days' WHERE id = :id", id=resumable)

    dry = await summarise_activity(session_factory, retention_days=180, dry_run=True)
    assert old in dry and resumable not in dry
    assert await event_types(session_factory, old)  # dry run changed nothing
    await summarise_activity(session_factory, retention_days=180)
    run = await run_row(session_factory, old)
    assert run.activity_summary["events"] == {"run.queued": 1}
    assert run.activity_summary["tool_calls"] == {"search": {"completed": 1}}
    assert run.activity_summarised_at is not None
    async with session_factory() as s:
        left = (await s.execute(text(
            "SELECT (SELECT count(*) FROM agent_event WHERE run_id = :r) + "
            "(SELECT count(*) FROM agent_tool_invocation WHERE run_id = :r)"), {"r": old}
        )).scalar_one()
    assert left == 0
    assert await event_types(session_factory, resumable)  # kept: it can still resume


async def test_the_spend_report_prices_per_day_per_invitee_and_per_task(session_factory) -> None:
    me = await new_user(session_factory)
    await seed_spend(session_factory, me, input_tokens=400_000, output_tokens=100_000)
    await seed_spend(session_factory, me, input_tokens=0, output_tokens=0,
                     at=datetime.now(UTC) - timedelta(days=30))
    async with session_factory() as s:
        report = await spend_report(s, PRICES, days=1)
    mine = [r for r in report.by_invitee if r.user_id == me]
    assert len(mine) == 1 and mine[0].inr == pytest.approx(95.0 + 95.0)
    assert sum(r.inr for r in report.by_day) >= mine[0].inr


async def test_an_operator_can_fail_a_stuck_run_and_it_stays_resumable(
    session_factory, user_id
) -> None:
    run_id = await submit_run(session_factory, user_id, "wedged")
    await _sql(session_factory, "UPDATE agent_run SET status = 'running', lease_token = 'w' "
               "WHERE id = :id", id=run_id)
    async with session_factory() as s:
        assert await fail_stuck_run(s, run_id, reason="worker wedged")
        await s.commit()
    run = await run_row(session_factory, run_id)
    assert run.status == RunStatus.FAILED.value and "worker wedged" in run.error
    assert run.lease_token is None and run.dispatch_version == 2
    assert (await event_types(session_factory, run_id))[-1] == "run.failed"
    async with session_factory() as s:
        assert not await fail_stuck_run(s, run_id, reason="again")  # not running now


# --------------------------------------------------------------------------
# LLM observability O1 (#102): model-call and run-quality alerts, the views
# --------------------------------------------------------------------------

# Low ratios and small minimums: the shared database holds other tests' rows
# in the same window, so each test asserts on what it seeded, not on totals.
LLM_LOUD = AlertThresholds(
    lease_seconds=60, stuck_run_heartbeats=2, outbox_backlog=10**9, outbox_age_seconds=10**9,
    error_rate=1.0, error_rate_min_runs=10**9, daily_spend_inr=0, llm_failure_rate=0.001,
    llm_retry_rate=0.001, llm_min_calls=1, zero_tool_research_rate=0.001,
    zero_tool_research_min_runs=5, policy_replaced_rate=0.001, policy_replaced_min_runs=5)


async def _seed_call(session_factory, *, operation: str, status: str = "ok",  # type: ignore[no-untyped-def]
                     attempts: int = 1, duration_ms: int = 100, tokens: int = 10,
                     run_id: str | None = None) -> None:
    await _sql(session_factory,
               "INSERT INTO llm_usage_event (id, source, model, input_tokens, output_tokens,"
               " duration_ms, attempts, status, error_kind, operation, prompt_name,"
               " prompt_version, model_version, agent_run_id) VALUES (:id, 'eval_judge',"
               " 'gpt-test', :t, :t, :d, :a, :s, :k, :op, 'p', 3, 'gpt-test-build', :r)",
               id=str(uuid.uuid4()), t=0 if status == "failed" else tokens, d=duration_ms,
               a=attempts, s=status, k="timeout" if status == "failed" else None, op=operation,
               r=run_id)


async def test_failed_and_retried_model_calls_alert(session_factory) -> None:
    op = f"test.{uuid.uuid4().hex[:8]}"
    for _ in range(3):
        await _seed_call(session_factory, operation=op, status="failed", attempts=4)
    await _seed_call(session_factory, operation=op, attempts=2)
    alerts = await _alerts(session_factory, LLM_LOUD)
    assert alerts[LLM_FAILURE_RATE].details["failed"] >= 3
    assert alerts[LLM_RETRY_RATE].details["retried"] >= 4


async def test_zero_tool_research_runs_and_replaced_answers_alert(session_factory,
                                                                  user_id) -> None:
    """The "0 tasks" detector: finished supervisor runs whose research task
    made no tool call; and answers the answer policy had to replace."""
    for _ in range(5):
        rid = await submit_run(session_factory, user_id, "why?")
        await _sql(session_factory,
                   "UPDATE agent_run SET graph = 'supervisor', status = 'completed',"
                   " finished_at = now(), result = CAST(:r AS jsonb) WHERE id = :id",
                   id=rid, r='{"kind": "answer", "policy_replaced": true}')
        async with session_factory() as s:
            s.add(AgentTaskRow(id=str(uuid.uuid4()), run_id=rid, specialist="research",
                               description="find it", status="completed", dependencies=[],
                               tool_calls=0, attempts=1))
            await s.commit()
    alerts = await _alerts(session_factory, LLM_LOUD)
    assert alerts[ZERO_TOOL_RESEARCH].details["zero_tool_runs"] >= 5
    assert alerts[POLICY_REPLACED_RATE].details["replaced"] >= 5


async def test_the_daily_operation_view_breaks_calls_down(session_factory, user_id) -> None:
    """`v_llm_operation_daily`: calls, failures, tokens, latency percentiles of
    the calls that returned, and the retry rate, per operation. No INR."""
    op = f"test.{uuid.uuid4().hex[:8]}"
    rid = await submit_run(session_factory, user_id, "q")
    for ms, attempts in ((100, 1), (200, 1), (300, 2)):
        await _seed_call(session_factory, operation=op, duration_ms=ms, attempts=attempts,
                         run_id=rid)
    await _seed_call(session_factory, operation=op, status="failed", attempts=4,
                     duration_ms=9_000)
    async with session_factory() as s:
        (row,) = (await s.execute(text(
            "SELECT * FROM v_llm_operation_daily WHERE operation = :op"), {"op": op})).all()
        joined = (await s.execute(text(
            "SELECT run_graph, run_status FROM v_llm_calls WHERE operation = :op"
            " AND agent_run_id = :r"), {"op": op, "r": rid})).all()
    m = row._mapping
    assert (m["calls"], m["failures"], m["input_tokens"], m["output_tokens"]) == (4, 1, 30, 30)
    assert (m["prompt_version"], m["model_version"]) == (3, "gpt-test-build")
    assert m["p50_duration_ms"] == 200 and 280 <= m["p95_duration_ms"] <= 300
    assert float(m["retry_rate"]) == 0.5
    assert not any("inr" in k for k in m)
    assert len(joined) == 3 and {j.run_graph for j in joined} == {"ask"}
    assert all(j.run_status for j in joined)


async def test_health_lists_code_drafts(session_factory) -> None:
    name = f"zz{uuid.uuid4().hex[:6]}"
    async with session_factory() as s:
        repo = LlmRegistryRepository(s)
        await repo.create_prompt_draft(name, "t", origin="code", user_id=None, note=None,
                                       code_revision="abc1234def")
        await s.commit()
    try:
        alert = (await _alerts(session_factory, QUIET))[LLM_REGISTRY_CODE_DRAFTS]
        assert f"{name} (from code abc1234)" in alert.message
        assert alert.kind == "llm_registry_code_drafts"
    finally:
        await _sql(session_factory, "DELETE FROM llm_prompt_version WHERE prompt_name = :n",
                   n=name)
    after = await _alerts(session_factory, QUIET)
    gone = after.get(LLM_REGISTRY_CODE_DRAFTS)
    assert gone is None or name not in gone.message


async def test_code_drafts_are_informational(session_factory, monkeypatch) -> None:
    """A code draft is printed by `fdi-agent health` (marked info, the
    no-revision branch reading "(from code)") but neither makes it exit 1
    nor reaches Sentry."""
    import sentry_sdk

    from fdi.cli.agent import health_report
    from fdi.modules.agents.runtime.ops import INFO

    name = f"zz{uuid.uuid4().hex[:6]}"
    async with session_factory() as s:
        await LlmRegistryRepository(s).create_prompt_draft(
            name, "t", origin="code", user_id=None, note=None, code_revision=None)
        await s.commit()
    try:
        alert = (await _alerts(session_factory, QUIET))[LLM_REGISTRY_CODE_DRAFTS]
        assert f"{name} (from code)" in alert.message
        assert alert.severity == INFO
        sent: list[str] = []
        monkeypatch.setattr(sentry_sdk, "capture_message",
                            lambda message, **_: sent.append(message))
        assert AlertSink(cooldown_seconds=0).emit([alert]) == []
        assert sent == []
        lines, code = health_report([alert])
        assert code == 0 and lines[-1] == "healthy"
        assert lines[0].startswith("info llm_registry_code_drafts: ")
    finally:
        await _sql(session_factory, "DELETE FROM llm_prompt_version WHERE prompt_name = :n",
                   n=name)
