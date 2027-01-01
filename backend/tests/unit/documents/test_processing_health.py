"""What counts as work that piles up, and how the services are shown: over hand-written rows,
and over the real SQL on SQLite where that is what may go wrong."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from fdi.modules.documents.domain.health import BreakerRules, HealthView, Service
from fdi.modules.documents.domain.lanes import Lanes
from fdi.modules.documents.models import ServiceHealth
from fdi.modules.documents.repositories.health import HealthRepository
from fdi.modules.documents.repositories.queue import QueueRepository, WaitingStep
from fdi.modules.documents.services.processing_health import (
    Backlog,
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
         again: float | None = None, beat: float | None = None, error: bool = False,
         in_batch: bool = False) -> WaitingStep:
    """Times are in minutes from now."""
    def at(minutes: float | None) -> datetime | None:
        return None if minutes is None else NOW + timedelta(minutes=minutes)

    return WaitingStep(
        run_id=run, doc_id=f"report-{run}", stage=stage, running=running,
        due_since=NOW + timedelta(minutes=due), available_at=at(due if again is None else again),
        heartbeat_at=at(beat), failed_to_start=error, in_batch=in_batch)


def late(*steps: WaitingStep, away: dict[Service, HealthView] | None = None,
         last_start: float | None = None, limit: int = 2,
         lanes: Lanes | None = None, last_stage: str = "chunks") -> Backlog | None:
    return backlog(
        steps, away or {}, now=NOW, longer_than=HOUR, lanes=lanes or Lanes(limit),
        last_starts={} if last_start is None else {
            last_stage: NOW + timedelta(minutes=last_start)})


def working(run: str, **how: bool) -> WaitingStep:
    """At work for 70 minutes, as reading the sections of a long Report is."""
    return step(run, "semantic", due=-70, running=True, beat=-1, **how)


def test_nothing_moves_when_steps_are_due_and_none_starts() -> None:
    assert late(step("a", due=-59)) is None
    found = late(step("a", due=-90), step("b", due=-120), step("c", due=-10), last_start=-61)
    assert found is not None
    assert (found.steps, found.reports, found.oldest_seconds) == (2, 2, 2 * HOUR)
    assert found.causes == {"standing_still": 2}


def test_waiting_for_a_place_is_not_standing_still() -> None:
    uploads = [step(str(n), due=-70) for n in range(5)]
    assert late(working("a"), working("b"), *uploads) is None
    found = late(working("a"), *uploads)
    assert found is not None, "a place is free, and nobody takes it"
    assert found.causes == {"standing_still": 5}


def test_a_queue_that_is_worked_off_after_an_outage_is_no_backlog() -> None:
    """All of it was due hours ago. One step at a time starts."""
    queue = [step(str(n), due=-300) for n in range(20)]
    assert late(*queue, last_start=-2) is None
    assert late(*queue, last_start=-61) is not None, "the workers have died meanwhile"


def test_a_batch_waits_for_its_own_share() -> None:
    mine, other = working("a", in_batch=True), step("b", in_batch=True)
    assert late(mine, other) is None, "the second place is kept for everyday uploads"
    found = late(mine, other, step("c"))
    assert found is not None and found.causes == {"standing_still": 1}, "the upload should start"
    assert late(other) is not None, "no step of a Batch is at work"
    assert late(mine, other, limit=3) is not None
    assert late(other, limit=1) is not None, "its share is never nothing"
    assert late(working("c"), other, limit=1) is None
    assert late(working("c"), other) is not None


def test_nothing_is_late_in_a_report_that_goes_on() -> None:
    assert late(step("a"), step("a", "quality", running=True, beat=-1)) is None


def test_what_waits_on_purpose_is_not_late() -> None:
    assert late(step("a", again=10)) is None, "its next attempt has a time"
    away = {Service.AZURE_OPENAI: HealthView()}
    assert late(step("a", "semantic"), step("a", "fog_reason"), away=away) is None
    assert late(step("b", "chunks"), away=away) is not None, "it does not need the model"


def test_a_step_that_cannot_be_started_is_late_whatever_else_goes_on() -> None:
    """The file store refuses the key: it is tried again and again, always a while from now."""
    found = late(step("a", again=10, error=True), working("b"), working("c"), last_start=-1)
    assert found is not None and found.causes == {"cannot_start": 1}
    assert late(step("a", due=-30, again=10, error=True)) is None


def test_the_error_of_an_outage_that_is_over_says_nothing() -> None:
    """`wait_for_service` leaves it, and the step is due."""
    assert late(step("a", error=True), last_start=-1) is None


def test_a_step_whose_worker_is_gone_is_late() -> None:
    assert late(step("a", due=-300, running=True, beat=-30)) is None
    found = late(step("a", due=-300, running=True, beat=-90), last_start=-1)
    assert found is not None
    assert (found.causes, found.oldest_seconds) == ({"worker_gone": 1}, 1.5 * HOUR)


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


def test_a_lane_whose_worker_is_gone_is_a_backlog_while_the_other_goes_on() -> None:
    """With `FDI_SPLIT_LANES` on and the worker for Azure's steps not started, say."""
    waits = step("a", "ocr", due=-90)
    two = Lanes(split=True)
    found = late(waits, lanes=two, last_start=-1, last_stage="chunks")
    assert found is not None and found.causes == {"standing_still": 1}
    assert late(waits, lanes=two, last_start=-1, last_stage="semantic") is None
    assert late(waits, last_start=-1, last_stage="chunks") is None, "one lane: it goes on"


def test_the_places_of_a_lane_are_counted_in_it() -> None:
    reading = [replace(working(run), stage="semantic") for run in "bc"]
    two = Lanes(split=True)
    assert late(step("a", "ocr", due=-90), *reading, lanes=two) is None
    assert late(step("a", "chunks", due=-90), *reading, lanes=two) is not None
    assert late(step("a", "chunks", due=-90), *reading) is None


async def test_the_queue_is_read_as_it_stands(db: Database) -> None:  # noqa: F811
    db.report("a")
    db.run("a", "first", **OPEN)
    db.step("a", "ocr", "done", 7, run="first")
    db.step("a", "chunks", "queued", 1, run="first", error="AccessDenied")
    db.step("a", "quality", "running", 2, run="first")
    db.step("a", "index", "queued", 30, run=None)  # from before Processing runs
    queue = QueueRepository(db)  # type: ignore[arg-type]
    found = {s.stage: s for s in await queue.open_steps()}
    assert set(found) == {"chunks", "quality"}
    assert found["chunks"].failed_to_start and not found["chunks"].running
    assert found["quality"].running and not found["quality"].failed_to_start
    assert not found["chunks"].in_batch
    assert {stage: at.minute for stage, at in (await queue.last_starts()).items()} == {
        "ocr": 7, "quality": 2, "chunks": 1}


async def test_what_a_batch_holds_back_waits_for_nothing(db: Database) -> None:  # noqa: F811
    """What is at work in a paused Batch is still looked at: its worker may be gone."""
    for batch in ("draft", "paused", "running"):
        db.batch(batch, batch)
        db.report(batch)
        db.run(batch, f"run-{batch}", batch_id=batch, **OPEN)
        db.step(batch, "chunks", "queued", 1, run=f"run-{batch}")
        db.step(batch, "quality", "running", 2, run=f"run-{batch}")
    found = await QueueRepository(db).open_steps()  # type: ignore[arg-type]
    assert sorted((s.doc_id, s.stage) for s in found) == [
        ("draft", "quality"), ("paused", "quality"), ("running", "chunks"),
        ("running", "quality")]
    assert all(s.in_batch for s in found)
