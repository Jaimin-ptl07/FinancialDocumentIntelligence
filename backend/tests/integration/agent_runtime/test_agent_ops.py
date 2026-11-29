"""Operating the agent system against Postgres (S10, stories 12-14): the alert
conditions, the alert sink's grouping and cooldown, activity retention, the
spend views, and the runbook's fail-a-stuck-run action."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from fdi.core.agent_runtime import RunStatus
from fdi.pipeline.agent_ops import (
    DAILY_SPEND,
    ERROR_RATE,
    OUTBOX_BACKLOG,
    STUCK_RUN,
    AlertSink,
    AlertThresholds,
    check_alerts,
    spend_report,
    summarise_activity,
)
from fdi.pipeline.agent_runs import fail_stuck_run
from fdi.pipeline.spend import SpendCap
from tests.integration.agent_runtime.conftest import event_types, new_user, run_row, submit_run
from tests.integration.agent_runtime.hardening_support import seed_spend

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
    for status in ("failed", "failed", "completed"):
        rid = await submit_run(session_factory, user_id, "x")
        await _sql(session_factory, "UPDATE agent_run SET status = :s, finished_at = now() "
                   "WHERE id = :id", s=status, id=rid)
    await seed_spend(session_factory, user_id, input_tokens=0, output_tokens=1_000_000)
    alerts = await _alerts(session_factory, AlertThresholds(
        lease_seconds=60, outbox_backlog=10**9, outbox_age_seconds=600, error_rate=0.5,
        error_rate_min_runs=3, daily_spend_inr=900.0))
    assert alerts[OUTBOX_BACKLOG].details["oldest_age_seconds"] >= 3600
    assert alerts[ERROR_RATE].value >= 0.5
    assert alerts[DAILY_SPEND].value >= 950.0
    await _sql(session_factory, "UPDATE outbox_event SET published_at = now() "
               "WHERE published_at IS NULL")


def test_the_sink_groups_by_kind_and_waits_out_its_cooldown(monkeypatch) -> None:
    import sentry_sdk

    from fdi.pipeline.agent_ops import Alert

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
