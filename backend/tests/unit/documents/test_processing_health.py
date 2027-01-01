"""What counts as work that piles up, and how the services are shown: over hand-written rows,
and over the real SQL on SQLite where that is what may go wrong."""

from datetime import UTC, datetime, timedelta

import pytest

from fdi.modules.documents.domain.health import BreakerRules, HealthView, Service
from fdi.modules.documents.models import ServiceHealth
from fdi.modules.documents.repositories.health import HealthRepository
from fdi.modules.documents.repositories.queue import QueueRepository, WaitingStep
from fdi.modules.documents.services.processing_health import (
    backlog,
    service_states,
    services_away,
)
from tests.unit.documents.test_status_repository import (
    Database,
    db,  # noqa: F401 -- a fixture
    no_clock,  # noqa: F401 -- a fixture
)

NOW = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
HOUR = 3600.0
OPEN = {"finished_at": None, "outcome": None}


def step(run: str, stage: str = "chunks", *, due: float = -90, running: bool = False,
         again: float | None = None, beat: float | None = None,
         not_started: bool = False) -> WaitingStep:
    """Times are in minutes from now."""
    def at(minutes: float | None) -> datetime | None:
        return None if minutes is None else NOW + timedelta(minutes=minutes)

    return WaitingStep(
        run_id=run, doc_id=f"report-{run}", stage=stage, running=running,
        due_since=NOW + timedelta(minutes=due), available_at=at(due if again is None else again),
        heartbeat_at=at(beat), not_started=not_started)


def late(*steps: WaitingStep, away: dict[Service, HealthView] | None = None):  # type: ignore[no-untyped-def]
    return backlog(steps, away or {}, now=NOW, longer_than=HOUR)


def test_a_step_that_is_due_too_long_is_late() -> None:
    assert late(step("a", due=-59)) is None
    found = late(step("a", due=-90), step("b", due=-120), step("c", due=-10))
    assert found is not None
    assert (found.steps, found.reports, found.oldest_seconds) == (2, 2, 2 * HOUR)
    assert (found.not_started, found.worker_gone) == (0, 0)


def test_nothing_is_late_in_a_report_that_goes_on() -> None:
    assert late(step("a"), step("a", "quality", running=True, beat=-1)) is None


def test_what_waits_on_purpose_is_not_late() -> None:
    assert late(step("a", again=10)) is None, "its next attempt has a time"
    away = {Service.AZURE_OPENAI: HealthView()}
    assert late(step("a", "semantic"), step("a", "fog_reason"), away=away) is None
    assert late(step("b", "chunks"), away=away) is not None, "it does not need the model"


def test_a_step_that_cannot_be_started_is_late() -> None:
    """The file store refuses the key: it is tried again and again, always a while from now."""
    found = late(step("a", again=10, not_started=True))
    assert found is not None and (found.steps, found.not_started) == (1, 1)


def test_a_step_whose_worker_is_gone_is_late() -> None:
    assert late(step("a", due=-300, running=True, beat=-30)) is None
    found = late(step("a", due=-300, running=True, beat=-90))
    assert found is not None and (found.worker_gone, found.oldest_seconds) == (1, 1.5 * HOUR)


@pytest.fixture
def away(monkeypatch: pytest.MonkeyPatch) -> dict[Service, HealthView]:
    """What the breakers say; their own SQL is Postgres'."""
    services: dict[Service, HealthView] = {}

    async def blocked(self: HealthRepository) -> dict[Service, HealthView]:
        return services

    monkeypatch.setattr(HealthRepository, "blocked", blocked)
    return services


def unwell(db: Database, service: Service) -> None:  # noqa: F811
    db.add(ServiceHealth(
        service=service, state="open", unavailable_since=NOW - timedelta(hours=1),
        retry_at=NOW + timedelta(minutes=5), last_error="refused: https://x/?sig=abc"))
    db.sync.flush()


async def test_times_are_shown_only_while_it_is_known_when_it_is_tried_again(
    db: Database, away: dict[Service, HealthView]  # noqa: F811
) -> None:
    for service in (Service.AZURE_OCR, Service.AZURE_OPENAI, Service.OBJECT_STORE,
                    Service.VECTOR_STORE):
        unwell(db, service)
    away |= {Service.AZURE_OCR: HealthView(), Service.AZURE_OPENAI: HealthView("s"),
             Service.OBJECT_STORE: HealthView(test_due=True)}
    db.report("a")
    db.run("a", "first", **OPEN)
    db.step("a", "ocr", "queued", 1, run="first")
    shown = {s.service: s for s in (await service_states(db, BreakerRules())).services}  # type: ignore[arg-type]

    assert {name: s.state for name, s in shown.items()} == {
        "azure_ocr": "unavailable", "azure_openai": "being_tried", "object_store": "not_tried",
        "vector_store": "available"}
    assert all((s.unavailable_since is None) == (s.retry_at is None) for s in shown.values())
    assert [name for name, s in shown.items() if s.retry_at] == ["azure_ocr"]
    assert shown["azure_ocr"].steps_waiting == shown["object_store"].steps_waiting == 1
    assert shown["azure_openai"].steps_waiting == 0
    assert shown["azure_ocr"].error == "refused: https://x/?…"
    assert shown["vector_store"].error is None, "its last error is history"


async def test_every_service_is_listed_before_any_has_failed(
    db: Database, away: dict[Service, HealthView]  # noqa: F811
) -> None:
    shown = await service_states(db, BreakerRules())  # type: ignore[arg-type]
    assert [s.state for s in shown.services] == ["available"] * len(Service)
    off = await service_states(db, BreakerRules(enabled=False))  # type: ignore[arg-type]
    assert {s.state for s in off.services} == {"not_watched"}


async def test_a_short_blip_is_no_alert_nor_a_service_nobody_needs(
    db: Database, away: dict[Service, HealthView], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    from fdi.modules.documents.repositories.status import StatusRepository

    async def now(self: StatusRepository) -> datetime:
        return NOW.replace(tzinfo=None)  # as SQLite returns what it stored

    monkeypatch.setattr(StatusRepository, "now", now)
    unwell(db, Service.VECTOR_STORE)
    db.sync.commit()
    away[Service.VECTOR_STORE] = HealthView()

    async def names(longer_than: float, rules: BreakerRules | None = None) -> list[str]:
        return [s.name for s in await services_away(
            db, rules or BreakerRules(), longer_than=longer_than)]  # type: ignore[arg-type]

    assert await names(300) == ["The search service"]
    assert await names(2 * HOUR) == []
    assert await names(300, BreakerRules(enabled=False)) == []
    away[Service.VECTOR_STORE] = HealthView(test_due=True)
    assert await names(300) == [], "it may be back"
    db.report("a")
    db.run("a", "first", **OPEN)
    db.step("a", "index", "queued", 1, run="first")
    assert await names(300) == ["The search service"]


async def test_the_queue_is_read_as_it_stands(db: Database) -> None:  # noqa: F811
    db.report("a")
    db.run("a", "first", **OPEN)
    db.step("a", "ocr", "done", 0, run="first")
    db.step("a", "chunks", "queued", 1, run="first", error="AccessDenied")
    db.step("a", "quality", "running", 2, run="first")
    db.step("a", "index", "queued", 3, run=None)  # from before Processing runs
    found = {s.stage: s for s in await QueueRepository(db).open_steps()}  # type: ignore[arg-type]
    assert set(found) == {"chunks", "quality"}
    assert found["chunks"].not_started and not found["chunks"].running
    assert found["quality"].running and not found["quality"].not_started
