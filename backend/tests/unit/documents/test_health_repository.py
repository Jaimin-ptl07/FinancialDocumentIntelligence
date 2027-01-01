"""The SQL of the circuit breakers, as Postgres gets it: every change locks the service's
row, and every time is the database's. What it does is in
tests/integration/documents/test_service_health.py."""

from collections.abc import Iterator
from datetime import date, datetime
from types import SimpleNamespace

from sqlalchemy import ClauseElement
from sqlalchemy.dialects import postgresql

from fdi.modules.documents.domain.health import HealthView
from fdi.modules.documents.models import ServiceHealth
from fdi.modules.documents.pipeline.failures import BreakerRules, Service
from fdi.modules.documents.repositories.health import HealthRepository

LLM = Service.AZURE_OPENAI


class Recorder:
    """A session that compiles each statement; `row` is the service's."""

    def __init__(self, row: ServiceHealth | None = None, rows: tuple[object, ...] = ()) -> None:
        self.row, self.rows = row, rows
        self.statements: list[str] = []

    def _record(self, statement: ClauseElement) -> None:
        compiled = statement.compile(dialect=postgresql.dialect())
        assert not [v for v in compiled.params.values() if isinstance(v, date | datetime)]
        self.statements.append(str(compiled))

    async def execute(self, statement: ClauseElement) -> Iterator[object]:
        self._record(statement)
        return iter(self.rows)

    async def scalar(self, statement: ClauseElement) -> object:
        self._record(statement)
        return self.row

    async def scalars(self, statement: ClauseElement) -> object:
        self._record(statement)
        return SimpleNamespace(one=lambda: self.row)

    async def flush(self) -> None: ...


def row(**values: object) -> ServiceHealth:
    return ServiceHealth(**{"service": "azure_openai", "state": "closed", "failures": 0,
                            **values})


def repository(s: Recorder) -> HealthRepository:
    return HealthRepository(s, BreakerRules())  # type: ignore[arg-type]


async def test_every_change_locks_the_row_of_the_service() -> None:
    s = Recorder(row())
    assert not await repository(s).failed(LLM, retry_after=None, error="nul \x00")
    assert s.row is not None and (s.row.failures, s.row.last_error) == (1, "nul ")
    await repository(s).succeeded(LLM)
    assert s.row.failures == 0
    assert await repository(s).take_test(LLM, "step")
    assert (s.row.state, s.row.test_step_id) == ("testing", "step")
    insert, *changes = s.statements
    assert "ON CONFLICT DO NOTHING" in insert and len(changes) == 3
    assert all("FOR UPDATE" in sql for sql in changes)


async def test_reading_locks_nothing() -> None:
    s = Recorder(rows=((LLM.value, "step", False),))
    assert await repository(s).blocked() == {LLM: HealthView("step", False)}
    s.rows = ()
    assert await repository(s).waited_out("step") == []
    assert not any("FOR UPDATE" in sql for sql in s.statements)
    assert all("clock_timestamp()" in sql for sql in s.statements)
    assert "FROM stage_run JOIN service_health ON" in s.statements[1]


async def test_a_failure_while_another_step_tries_the_service_changes_nothing() -> None:
    s = Recorder(row(state="testing", failures=3, cooldown_seconds=60.0, test_step_id="t"))
    assert await repository(s).failed(LLM, retry_after=300, error="x", step_id="other")
    assert s.row is not None and (s.row.state, s.row.test_step_id) == ("testing", "t")
    assert await repository(s).failed(LLM, retry_after=None, error="x", step_id="t")
    assert (s.row.state, s.row.test_step_id, s.row.cooldown_seconds) == ("open", None, 120)
