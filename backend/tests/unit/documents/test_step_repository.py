"""The SQL of claiming, renewing and ending a step: only the database's clock, and
always the lease token."""

from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import ClauseElement
from sqlalchemy.dialects import postgresql

from fdi.modules.documents.repositories.steps import StepRepository
from fdi.modules.jobs import LeaseLost


class Recorder:
    """A session that records each statement; `row` is what every one returns."""

    def __init__(self, row: object) -> None:
        self.row = row
        self.statements: list[tuple[str, dict[str, object]]] = []

    def _record(self, statement: ClauseElement) -> None:
        compiled = statement.compile(dialect=postgresql.dialect())
        self.statements.append((str(compiled), compiled.params))

    async def execute(self, statement: ClauseElement) -> object:
        self._record(statement)
        return SimpleNamespace(one_or_none=lambda: self.row)

    async def scalar(self, statement: ClauseElement) -> object:
        self._record(statement)
        return self.row


async def test_lease_time_is_the_databases() -> None:
    s = Recorder(("run", "doc", "a", 1, None))
    steps = StepRepository(s)  # type: ignore[arg-type]
    await steps.claim("step", "token")
    await steps.record_input("step", "token", stage_version=1, input_hash="h")
    await steps.renew("step", "token")
    await steps.finish("step", "token", output_hash="h", artifact_key="k")
    await steps.fail("step", "token", kind="code_error", error="boom")
    await steps.fail("step", None, kind="worker_lost", error="lost")

    assert len(s.statements) == 6
    for sql, params in s.statements:
        assert "clock_timestamp()" in sql
        assert "now()" not in sql, "now() is when the transaction began, before the lock"
        assert not [v for v in params.values() if isinstance(v, date | datetime)]
    claim, renew = s.statements[0][0], s.statements[2][0]
    assert "started_at=clock_timestamp()" in claim and "heartbeat_at=clock_timestamp()" in claim
    assert "heartbeat_at=clock_timestamp()" in renew


async def test_every_write_of_a_worker_is_conditional_on_its_token() -> None:
    s = Recorder("step")
    steps = StepRepository(s)  # type: ignore[arg-type]
    await steps.record_input("step", "token", stage_version=1, input_hash="h")
    await steps.renew("step", "token")
    await steps.finish("step", "token", output_hash="h", artifact_key="k")
    await steps.fail("step", "token", kind="code_error", error="boom")
    for sql, params in s.statements:
        assert "stage_run.lease_token = " in sql.split("WHERE")[1]
        assert "token" in params.values() and "running" in params.values()


async def test_a_write_that_matches_no_row_is_a_lost_lease() -> None:
    steps = StepRepository(Recorder(None))  # type: ignore[arg-type]
    assert await steps.claim("step", "token") is None
    for write in (steps.renew("step", "token"), steps.give_back("step", "token"),
                  steps.finish("step", "token", output_hash="h", artifact_key="k"),
                  steps.fail("step", "token", kind="code_error", error="boom"),
                  steps.fail("step", None, kind="worker_lost", error="lost")):
        with pytest.raises(LeaseLost):
            await write


async def test_a_step_cannot_finish_without_a_stored_result() -> None:
    """`settle_run` ignores a done row without one, and would queue the step for ever."""
    s = Recorder("step")
    with pytest.raises(ValueError, match="without a stored result"):
        await StepRepository(s).finish(  # type: ignore[arg-type]
            "step", "token", output_hash="h", artifact_key="")
    assert s.statements == []


async def test_only_a_queued_step_that_waits_is_made_due() -> None:
    """One that is due may have a message under way already, or be running."""
    s = Recorder(None)
    await StepRepository(s).make_due(SimpleNamespace(id="step"))  # type: ignore[arg-type]
    (sql, params), (restart, _) = s.statements
    assert "stage_run.available_at > clock_timestamp()" in sql.split("WHERE")[1]
    assert "queued" in params.values() and params["attempt"] == 1
    assert params["dispatched_at"] is None
    assert "owed_since=clock_timestamp()" in restart, "one an outage holds up too"
    assert "available_at" not in restart


async def test_a_step_that_could_not_start_waits_by_how_long_it_was_due() -> None:
    """A retry was queued before it was due: its own wait is no sign of an outage."""
    s = Recorder("step")
    assert await StepRepository(s).postpone("step", "no MinIO")  # type: ignore[arg-type]
    [(sql, _)] = s.statements
    due_since = "greatest(coalesce(stage_run.owed_since, stage_run.available_at"
    assert f"owed_since={due_since}" in sql, "kept for the next time"
    assert f"clock_timestamp() - {due_since}" in sql


async def test_what_waited_in_a_batch_is_not_owed_for_that_time() -> None:
    s = Recorder(True)
    await StepRepository(s).owed_longer_than("step", 60)  # type: ignore[arg-type]
    [(sql, _)] = s.statements
    assert "greatest(coalesce(" in sql and "processing_batch.resumed_at" in sql


async def test_a_step_given_back_is_as_it_was_before_the_attempt() -> None:
    s = Recorder("step")
    await StepRepository(s).give_back("step", "token")  # type: ignore[arg-type]
    [(sql, params)] = s.statements
    changed = sql.split("WHERE")[0]
    assert params["status"] == "queued" and params["rerun_requested"] is False
    assert {params[c] for c in ("lease_token", "started_at", "heartbeat_at", "dispatched_at")} == {
        None}
    assert "attempt" not in changed and "available_at" not in changed
    assert "stage_run.lease_token = " in sql.split("WHERE")[1]


async def test_a_step_that_has_to_pay_keeps_what_it_needs_until_it_is_claimed() -> None:
    s = Recorder("step")
    await StepRepository(s).give_back(  # type: ignore[arg-type]
        "step", "token", has_to_pay=True, needs_inr=Decimal("6.0000"))
    [(_, params)] = s.statements
    assert (params["error_kind"], params["gaps"]) == (
        "spending_limit", {"needs_inr": "6.0000"})
    s = Recorder(None)
    await StepRepository(s).claim("step", "token")  # type: ignore[arg-type]
    [(_, params)] = s.statements
    assert params["error_kind"] is None and params["gaps"] is None


async def test_how_long_a_step_is_owed_is_asked_of_the_database() -> None:
    s = Recorder(True)
    assert await StepRepository(s).owed_longer_than("step", 60)  # type: ignore[arg-type]
    [(sql, _)] = s.statements
    assert ("coalesce(stage_run.owed_since, stage_run.available_at, stage_run.created_at)"
            in sql) and "clock_timestamp() - make_interval" in sql
