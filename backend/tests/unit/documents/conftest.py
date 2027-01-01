"""The circuit breakers kept in memory, for every test here that runs or sends steps.
The same on a real Postgres is in tests/integration/documents/test_service_health.py."""

from dataclasses import dataclass, field

import pytest

from fdi.modules.documents.domain.health import BreakerState, HealthView, after_failure
from fdi.modules.documents.pipeline.failures import BreakerRules, Service
from fdi.modules.documents.services import outages


@dataclass
class _Row:
    state: BreakerState = BreakerState.CLOSED
    failures: int = 0
    cooldown: float = 0.0
    retry_at: float = 0.0
    test_step_id: str | None = None


@dataclass
class Health:
    """Stands in for `HealthRepository`, and for the clock: `now` is in seconds. A test
    that is lost ends when a test says so (`lost`)."""

    now: float = 0.0
    rows: dict[Service, _Row] = field(default_factory=dict)
    lost: set[str] = field(default_factory=set)
    rules: BreakerRules = field(default_factory=BreakerRules)
    used: int = 0

    def __call__(self, session: object, rules: BreakerRules) -> "Health":
        self.rules, self.used = rules, self.used + 1
        return self

    def state(self, service: Service) -> str:
        return self.rows[service].state if service in self.rows else "closed"

    def open(self, service: Service, *, test_in: float = 30.0) -> None:
        self.rows[service] = _Row(BreakerState.OPEN, 3, 30.0, self.now + test_in)

    async def succeeded(self, service: Service, *, step_id: str | None = None) -> None:
        row = self.rows.get(service, _Row())
        if row.state == BreakerState.CLOSED or self._is_test(service, step_id):
            self.rows[service] = _Row()

    async def passed(self, service: Service, step_id: str) -> None:
        if self._is_test(service, step_id):
            self.rows[service] = _Row()

    async def unproved(self, service: Service, step_id: str) -> None:
        if self._is_test(service, step_id):
            row = self.rows[service]
            row.state, row.test_step_id = BreakerState.OPEN, None
            row.retry_at = self.now + row.cooldown

    def _is_test(self, service: Service, step_id: str | None) -> bool:
        row = self.rows.get(service, _Row())
        return row.state == BreakerState.TESTING and row.test_step_id == step_id

    async def failed(self, service: Service, *, retry_after: float | None, error: str,
                     step_id: str | None = None) -> bool:
        row = self.rows.setdefault(service, _Row())
        is_test = row.state == BreakerState.TESTING and row.test_step_id == step_id
        if row.state == BreakerState.CLOSED:
            row.failures += 1
        elif not is_test:
            return True
        opening = after_failure(self.rules, failures=row.failures, asked=retry_after,
                                tested_after=row.cooldown if is_test else None)
        if opening is None:
            return False
        row.state, row.cooldown, row.test_step_id = BreakerState.OPEN, opening.cooldown, None
        row.retry_at = self.now + opening.test_in
        return True

    async def blocked(self) -> dict[Service, HealthView]:
        return {service: HealthView(row.test_step_id, self._due(row))
                for service, row in self.rows.items() if row.state != BreakerState.CLOSED}

    async def take_test(self, service: Service, step_id: str) -> bool:
        row = self.rows.get(service, _Row())
        if row.state == BreakerState.CLOSED or not self._due(row):
            return False
        row.state, row.test_step_id = BreakerState.TESTING, step_id
        return True

    def _due(self, row: _Row) -> bool:
        return (row.retry_at <= self.now if row.state == BreakerState.OPEN
                else row.test_step_id in self.lost)


@pytest.fixture(autouse=True)
def health(monkeypatch: pytest.MonkeyPatch) -> Health:
    health = Health()
    monkeypatch.setattr(outages, "HealthRepository", health)
    return health
