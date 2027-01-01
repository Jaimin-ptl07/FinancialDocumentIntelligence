"""Whether processing as a whole is well: the state of the outside services, and the three
things an operator is alerted to (E2 spec §5.3, §10). `fdi.modules.agents` asks for them
(`runtime/ops.py`), so none of them holds a technical text."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final, Literal

from sqlalchemy.ext.asyncio import AsyncSession

from fdi.modules.documents.domain.health import Away, BreakerRules, Service, needed_services
from fdi.modules.documents.domain.lanes import Lanes
from fdi.modules.documents.repositories.health import HealthRepository
from fdi.modules.documents.repositories.queue import QueueRepository, WaitingStep
from fdi.modules.documents.repositories.status import StatusRepository
from fdi.modules.documents.repositories.stopped import StoppedLately, StoppedRepository
from fdi.modules.documents.services.technical_text import shown_error
from fdi.modules.documents.stopped_schemas import ServiceStateOut, ServiceStatesOut

State = Literal["available", "unavailable", "being_tried", "not_tried", "not_watched"]

SERVICE_NAMES: Final[Mapping[Service, str]] = {
    Service.AZURE_OCR: "Azure, for reading PDFs",
    Service.AZURE_OPENAI: "Azure, for the language model",
    Service.VECTOR_STORE: "The search service",
    Service.OBJECT_STORE: "The file store",
}

_MESSAGES: Final[Mapping[State, str]] = {
    "available": "Available",
    "unavailable": "Unavailable. The steps that need it wait, and go on by themselves",
    "being_tried": "One step is finding out whether it is back",
    "not_tried": "It was unavailable when it was last needed. The next step that needs it "
                 "tries it",
    "not_watched": "Not watched: the setting that holds steps back is off",
}


async def service_states(s: AsyncSession, rules: BreakerRules) -> ServiceStatesOut:
    queue = QueueRepository(s)
    away = await HealthRepository(s, rules).blocked() if rules.enabled else {}
    rows = await queue.services()
    waiting = _waiting_for(away, await queue.open_steps() if away else ())
    services: list[ServiceStateOut] = []
    for service in Service:
        state, row = _state(service, away, rules), rows.get(service)
        known = row is not None and state not in ("available", "not_watched")
        error, cut = shown_error(row.error) if row is not None and known else (None, False)
        # A time it is tried again at is only known between two tests.
        times = row is not None and state == "unavailable"
        services.append(ServiceStateOut(
            service=service, name=SERVICE_NAMES[service], state=state, message=_MESSAGES[state],
            unavailable_since=row.unavailable_since if row is not None and times else None,
            retry_at=row.retry_at if row is not None and times else None,
            steps_waiting=waiting.get(service, 0), error=error, error_cut=cut))
    return ServiceStatesOut(services=services)


def _state(service: Service, away: Away, rules: BreakerRules) -> State:
    if not rules.enabled:
        return "not_watched"
    if service not in away:
        return "available"
    if away[service].test_due:
        return "not_tried"
    return "being_tried" if away[service].test_step_id else "unavailable"


def _waiting_for(away: Away, steps: Sequence[WaitingStep]) -> dict[Service, int]:
    waiting: dict[Service, int] = {}
    for step in steps:
        for service in needed_services(step.stage):
            if service in away and not step.running:
                waiting[service] = waiting.get(service, 0) + 1
    return waiting


# --- what an operator is alerted to -------------------------------------------


@dataclass(frozen=True)
class AwayService:
    name: str
    since: datetime
    steps_waiting: int


@dataclass(frozen=True)
class Backlog:
    """Steps that do not move. `causes`: for how many of them each holds.

    - `cannot_start`: a worker tries to start it again and again, and cannot.
    - `worker_gone`: it is running, and nobody is at work on it.
    - `standing_still`: it is due, there is a place for it, and no step starts."""

    steps: int
    reports: int
    oldest_seconds: float
    causes: Mapping[str, int]


async def stopped_lately(s: AsyncSession, *, hours: float) -> StoppedLately | None:
    """The steps that stopped in the last `hours` and were not retried since. An old one is
    in the list, and no news."""
    return await StoppedRepository(s).lately(hours)


async def services_away(
    s: AsyncSession, rules: BreakerRules, *, longer_than: float
) -> list[AwayService]:
    """In seconds. Not one that nothing has needed since it was last tried: it may be back."""
    if not rules.enabled or not (away := await HealthRepository(s, rules).blocked()):
        return []
    queue = QueueRepository(s)
    rows, waiting = await queue.services(), _waiting_for(away, await queue.open_steps())
    latest = await StatusRepository(s).now() - timedelta(seconds=longer_than)
    found: list[AwayService] = []
    for service in sorted(away):
        row = rows.get(service)
        if row is None or row.unavailable_since is None or row.unavailable_since > latest:
            continue
        if waiting.get(service) or not away[service].test_due:
            found.append(AwayService(
                SERVICE_NAMES[service], row.unavailable_since, waiting.get(service, 0)))
    return found


async def processing_backlog(
    s: AsyncSession, rules: BreakerRules, *, lanes: Lanes, longer_than: float
) -> Backlog | None:
    """In seconds."""
    away = await HealthRepository(s, rules).blocked() if rules.enabled else {}
    queue = QueueRepository(s)
    return backlog(
        await queue.open_steps(), away, last_starts=await queue.last_starts(),
        lanes=lanes, now=await StatusRepository(s).now(), longer_than=longer_than)


def backlog(
    steps: Sequence[WaitingStep], away: Away, *, last_starts: Mapping[str, datetime],
    lanes: Lanes, now: datetime, longer_than: float,
) -> Backlog | None:
    """What has not moved for `longer_than`. `last_starts`: when a step was last taken, by
    stage. Work that only waits for its turn is none, however long that takes: as long as
    steps start, or all places are taken, the queue goes on. Each lane is judged alone: the
    worker of one may be gone while the other's goes on."""
    latest = now - timedelta(seconds=longer_than)

    def still(step: WaitingStep) -> datetime:
        return step.heartbeat_at or step.due_since if step.running else step.due_since

    def has_time(step: WaitingStep) -> bool:
        return step.available_at is not None and step.available_at > now

    def waits_for_service(step: WaitingStep) -> bool:
        return any(service in away for service in needed_services(step.stage))

    running = [step for step in steps if step.running]
    queued = [step for step in steps if not step.running and not waits_for_service(step)]
    gone = [step for step in running if still(step) <= latest]
    cannot_start = [step for step in queued
                    if step.failed_to_start and has_time(step) and still(step) <= latest]

    # What else a Report has queued may come after its step that is at work, or that waits
    # for its time or a service.
    goes_on = {step.run_id for step in steps
               if (step not in gone if step.running else has_time(step) or waits_for_service(step))}
    standing: list[WaitingStep] = []
    for lane in lanes.all():
        if any(at > latest for stage, at in last_starts.items() if lane.takes(stage)):
            continue
        at_work = [step for step in running if step not in gone and lane.takes(step.stage)]
        places = lane.limit - len(at_work)
        for_batches = min(places, lane.for_batches - sum(step.in_batch for step in at_work))
        standing += [
            step for step in queued
            if lane.takes(step.stage) and step.run_id not in goes_on and still(step) <= latest
            and (for_batches if step.in_batch else places) > 0]

    found = [*gone, *cannot_start, *standing]
    if not found:
        return None
    causes = {"cannot_start": cannot_start, "worker_gone": gone, "standing_still": standing}
    return Backlog(
        steps=len(found), reports=len({step.doc_id for step in found}),
        oldest_seconds=(now - min(map(still, found))).total_seconds(),
        causes={name: len(those) for name, those in causes.items() if those})
