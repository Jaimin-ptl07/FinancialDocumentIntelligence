"""`fdi-agent` against the real containers (S6): the deploy step is
idempotent, and one relay tick publishes what the API never did."""

import pytest
from sqlalchemy import text

from fdi.platform.config import get_settings
from tests.conftest import TEST_SIGNING_SECRET
from tests.integration.agent_runtime.conftest import submit_run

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
    # Imported only now: fdi.workers.app builds Settings at import (see
    # tests/integration/conftest.py::stub_fdi_env for why).
    from fdi.workers.agent_cli import amain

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
