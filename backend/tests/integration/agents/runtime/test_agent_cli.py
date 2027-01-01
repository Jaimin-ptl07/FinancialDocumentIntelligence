"""`fdi-agent` against the real containers (S6): the deploy step is
idempotent, and one relay tick publishes what the API never did."""

import pytest
from sqlalchemy import text

from fdi.core.config import get_settings
from tests.conftest import TEST_SIGNING_SECRET
from tests.integration.agents.runtime.conftest import submit_run

pytestmark = pytest.mark.integration


@pytest.fixture
def relay_env(monkeypatch, postgres_url, amqp_url, redis_url, minio_endpoint, _checkpoints):
    for key, value in {
        "FDI_DATABASE_URL": postgres_url, "FDI_BROKER_URL": amqp_url,
        "FDI_RESULT_BACKEND": redis_url, "FDI_S3_ENDPOINT": minio_endpoint,
        "FDI_S3_ACCESS_KEY": "minioadmin", "FDI_S3_SECRET_KEY": "minioadmin",
        "FDI_AUTH_SECRET": TEST_SIGNING_SECRET,
    }.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()
    # Imported only now, after the env: the relay publishes through
    # fdi.workers.app, which reads Settings on its first conf read.
    from fdi.cli.agent import amain

    yield amain
    get_settings.cache_clear()


async def test_setup_checkpoints_is_idempotent(relay_env, capsys) -> None:
    assert await relay_env(["setup-checkpoints"]) == 0
    assert await relay_env(["setup-checkpoints"]) == 0
    assert "checkpoint tables ready" in capsys.readouterr().out


async def test_one_relay_tick_publishes_a_stranded_run(relay_env, session_factory, user_id
                                                       ) -> None:
    run_id = await submit_run(session_factory, user_id, "stranded")  # committed, unpublished
    assert await relay_env(["relay", "--once"]) == 0
    async with session_factory() as s:
        published = (await s.execute(text(
            "SELECT published_at IS NOT NULL FROM outbox_event "
            "WHERE payload->>'run_id' = :id"), {"id": run_id})).scalar_one()
    assert published  # on the real broker, routed to fdi.agent


async def test_purge_dry_run_lists_without_deleting(relay_env, capsys) -> None:
    assert await relay_env(["purge-checkpoints", "--dry-run"]) == 0
    assert "would purge" in capsys.readouterr().out


async def test_health_exits_zero_when_quiet_and_one_when_an_alert_holds(
    relay_env, session_factory, capsys, monkeypatch
) -> None:
    # Thresholds nothing else in the shared database trips.
    for key, value in {"FDI_ALERT_OUTBOX_BACKLOG": "1000000000",
                       "FDI_ALERT_OUTBOX_AGE_SECONDS": "1000000000",
                       "FDI_ALERT_ERROR_RATE_MIN_RUNS": "1000000000",
                       "FDI_ALERT_DAILY_SPEND_INR": "0",
                       "FDI_ALERT_STUCK_RUN_HEARTBEATS": "1000"}.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()
    assert await relay_env(["health"]) == 0
    assert "healthy" in capsys.readouterr().out

    monkeypatch.setenv("FDI_ALERT_OUTBOX_AGE_SECONDS", "1")
    get_settings.cache_clear()
    async with session_factory() as s:
        await s.execute(text(
            "INSERT INTO outbox_event (id, topic, payload, created_at, attempts, available_at) "
            "VALUES (gen_random_uuid()::text, 'agent_run', '{}'::jsonb, "
            "now() - interval '1 hour', 0, now() + interval '1 hour')"))
        await s.commit()
    try:
        assert await relay_env(["health"]) == 1
        assert "outbox_backlog" in capsys.readouterr().out
    finally:
        async with session_factory() as s:
            await s.execute(text("UPDATE outbox_event SET published_at = now() "
                                 "WHERE published_at IS NULL"))
            await s.commit()


async def test_costs_and_purge_activity_and_fail_run(relay_env, session_factory, user_id,
                                                      capsys) -> None:
    assert await relay_env(["costs", "--days", "1"]) == 0
    assert "per completed task" in capsys.readouterr().out
    assert await relay_env(["purge-activity", "--dry-run"]) == 0
    assert "would summarise" in capsys.readouterr().out

    run_id = await submit_run(session_factory, user_id, "wedged")
    async with session_factory() as s:
        await s.execute(text("UPDATE agent_run SET status = 'running' WHERE id = :id"),
                        {"id": run_id})
        await s.commit()
    assert await relay_env(["fail-run", run_id, "--reason", "test"]) == 0
    assert "marked failed" in capsys.readouterr().out
    assert await relay_env(["fail-run", run_id]) == 1


async def test_a_relay_tick_purges_old_quota_windows(relay_env, session_factory, user_id) -> None:
    async with session_factory.begin() as s:
        await s.execute(text(
            "INSERT INTO daily_quota (bucket, user_id, window_start, count) "
            "VALUES ('jobs', :user, now() - interval '8 days', 1)"), {"user": user_id})

    assert await relay_env(["relay", "--once"]) == 0

    async with session_factory() as s:
        left = await s.scalar(text("SELECT count(*) FROM daily_quota WHERE user_id = :user"),
                              {"user": user_id})
    assert left == 0
