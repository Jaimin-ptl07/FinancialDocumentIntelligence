"""Migrations 0041, 0043, 0047 and 0048 on a database with rows in it, up and down. It runs in a
database of its own: the shared one is already at head."""

import asyncio
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
import sqlalchemy
from alembic import command
from alembic.config import Config
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from fdi.core.config import get_settings
from tests.integration.conftest import BACKEND_DIR

pytestmark = pytest.mark.integration


def _execute(url: str, *statements: str) -> list[dict[str, Any]]:
    """Run the statements, each committed; the rows of the last one."""

    async def run() -> list[dict[str, Any]]:
        engine = create_async_engine(url, isolation_level="AUTOCOMMIT")
        try:
            async with engine.connect() as conn:
                for statement in statements:
                    result = await conn.execute(sqlalchemy.text(statement))
                return [dict(r) for r in result.mappings()] if result.returns_rows else []
        finally:
            await engine.dispose()

    return asyncio.run(run())


@pytest.fixture
def own_database(
    postgres_url: str, stub_fdi_env: None, monkeypatch: pytest.MonkeyPatch
) -> Iterator[str]:
    name = f"migration_{uuid.uuid4().hex}"
    url = make_url(postgres_url).set(database=name).render_as_string(hide_password=False)
    _execute(postgres_url, f'CREATE DATABASE "{name}"')
    monkeypatch.setenv("FDI_DATABASE_URL", url)
    get_settings.cache_clear()
    yield url
    _execute(postgres_url, f'DROP DATABASE "{name}" WITH (FORCE)')


def test_old_rows_survive_the_migration_both_ways(own_database: str) -> None:
    alembic = Config(str(BACKEND_DIR / "alembic.ini"))
    command.upgrade(alembic, "0040")
    _execute(
        own_database,
        "INSERT INTO document (id) VALUES ('d')",
        "INSERT INTO stage_run (id, doc_id, stage_name, stage_version, input_hash, status) VALUES "
        "('done', 'd', 'ocr', 3, 'ih', 'done'), ('failed', 'd', 'chunks', 1, 'ih', 'failed'), "
        "('lost1', 'd', 'graph', 1, 'ih', 'running'), ('lost2', 'd', 'graph', 1, 'ih', 'running')",
    )

    command.upgrade(alembic, "0041")
    rows = _execute(own_database, "SELECT * FROM stage_run ORDER BY id")
    assert [(r["id"], r["status"], r["error_kind"]) for r in rows] == [
        ("done", "done", None), ("failed", "failed", None),
        ("lost1", "failed", "interrupted"), ("lost2", "failed", "interrupted")]
    assert {(r["attempt"], r["rerun_requested"], r["processing_run_id"]) for r in rows} == {
        (1, False, None)}
    assert _execute(own_database, "SELECT id FROM processing_run") == [], "nothing is reprocessed"

    _execute(
        own_database,
        "INSERT INTO processing_run (id, doc_id, from_stage, plan) VALUES ('r', 'd', 'ocr', '[]')",
        "INSERT INTO stage_run (id, doc_id, stage_name, status, processing_run_id) "
        "VALUES ('owed', 'd', 'ocr', 'queued', 'r')",
    )
    [run] = _execute(own_database, "SELECT requested_steps::text AS owed FROM processing_run")
    assert run["owed"] == "[]"
    command.downgrade(alembic, "0040")
    rows = _execute(own_database, "SELECT * FROM stage_run ORDER BY id")
    assert [(r["id"], r["status"], r["stage_version"], r["input_hash"]) for r in rows] == [
        ("done", "done", 3, "ih"), ("failed", "failed", 1, "ih"), ("lost1", "failed", 1, "ih"),
        ("lost2", "failed", 1, "ih"), ("owed", "failed", 0, "")]
    command.upgrade(alembic, "0041")


def test_the_breakers_can_be_taken_back(own_database: str) -> None:
    """0043 on a database with a step in it, up, down and up again."""
    alembic = Config(str(BACKEND_DIR / "alembic.ini"))
    command.upgrade(alembic, "0042")
    _execute(
        own_database,
        "INSERT INTO document (id) VALUES ('d')",
        "INSERT INTO stage_run (id, doc_id, stage_name, status) "
        "VALUES ('s', 'd', 'ocr', 'queued')")
    command.upgrade(alembic, "0043")
    _execute(own_database, "INSERT INTO service_health (service) VALUES ('azure_ocr')")
    assert _execute(own_database, "SELECT state, failures FROM service_health") == [
        {"state": "closed", "failures": 0}]
    command.downgrade(alembic, "0042")
    command.upgrade(alembic, "0043")
    assert _execute(own_database, "SELECT owed_since FROM stage_run") == [{"owed_since": None}]


def test_the_batches_can_be_taken_back(own_database: str) -> None:
    """0047 on a database with a Processing run in it, up, down and up again."""
    alembic = Config(str(BACKEND_DIR / "alembic.ini"))
    command.upgrade(alembic, "0046")
    _execute(
        own_database,
        "INSERT INTO document (id) VALUES ('d')",
        "INSERT INTO app_user (id, email, password_hash) VALUES ('u', 'u@example.test', 'x')",
        "INSERT INTO processing_run (id, doc_id, from_stage, plan, cost_inr) "
        "VALUES ('r', 'd', 'ocr', '[]', 5)")
    command.upgrade(alembic, "0047")
    assert _execute(own_database, "SELECT batch_id FROM processing_run") == [{"batch_id": None}]
    _execute(
        own_database,
        "INSERT INTO processing_batch (id, name, owner_id, spending_limit_inr) "
        "VALUES ('b', 'Ten banks', 'u', 100)",
        "UPDATE processing_run SET batch_id = 'b'")
    assert _execute(own_database, "SELECT status FROM processing_batch") == [{"status": "draft"}]
    for wrong in ("spending_limit_inr = 0", "status = 'paused'", "status = 'finished'",
                  "pause_reason = 'person'"):
        with pytest.raises(sqlalchemy.exc.IntegrityError):
            _execute(own_database, f"UPDATE processing_batch SET {wrong}")
    with pytest.raises(RuntimeError, match="close-open-steps"):  # it would be started, and paid
        command.downgrade(alembic, "0046")
    _execute(own_database, "UPDATE processing_batch SET status = 'finished', finished_at = now()")
    command.downgrade(alembic, "0046")
    command.upgrade(alembic, "0047")
    [run] = _execute(own_database, "SELECT batch_id, cost_inr FROM processing_run")
    assert run["batch_id"] is None and run["cost_inr"] == 5


def test_the_saved_answers_can_be_taken_back(own_database: str) -> None:
    """0048, up, down and up again. They go with the person they are for."""
    alembic = Config(str(BACKEND_DIR / "alembic.ini"))
    command.upgrade(alembic, "0047")
    _execute(own_database,
             "INSERT INTO app_user (id, email, password_hash) VALUES ('u', 'u@example.test', 'x')")
    for _ in range(2):
        command.upgrade(alembic, "0048")
        _execute(
            own_database,
            "INSERT INTO idempotency_key (user_id, route, key, request_hash) "
            "VALUES ('u', 'ask', 'k', 'h')")
        command.downgrade(alembic, "0047")
    command.upgrade(alembic, "0048")
    _execute(
        own_database,
        "INSERT INTO idempotency_key (user_id, route, key, request_hash) "
        "VALUES ('u', 'ask', 'k', 'h')",
        "DELETE FROM app_user WHERE id = 'u'")
    assert _execute(own_database, "SELECT key FROM idempotency_key") == []
