"""Whether processing as a whole is well: the state of the outside services, and the three
things an operator is alerted to (E2 spec §5.3, §10). `fdi.modules.agents` asks for them
(`runtime/ops.py`), so none of them holds a technical text."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final, Literal

from sqlalchemy.ext.asyncio import AsyncSession

from fdi.modules.documents.domain.health import Away, BreakerRules, Service, needed_services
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
    """Steps that should have started, or ended, long ago. `not_started`: how many of them a
    worker tried to start and could not. `worker_gone`: how many are running with nobody at
    work on them."""

    steps: int
    reports: int
    oldest_seconds: float
    not_started: int
    worker_gone: int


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
    s: AsyncSession, rules: BreakerRules, *, longer_than: float
) -> Backlog | None:
    """In seconds."""
    away = await HealthRepository(s, rules).blocked() if rules.enabled else {}
    return backlog(await QueueRepository(s).open_steps(), away,
                   now=await StatusRepository(s).now(), longer_than=longer_than)


def backlog(
    steps: Sequence[WaitingStep], away: Away, *, now: datetime, longer_than: float
) -> Backlog | None:
    """Nothing is late in a Processing run that goes on, or that waits on purpose: for the
    time of its next attempt, or for a service that is away. The rest of its steps come after
    that."""
    latest = now - timedelta(seconds=longer_than)

    def waits_on_purpose(step: WaitingStep) -> bool:
        later = step.available_at is not None and step.available_at > now
        return (later and not step.not_started
                or any(service in away for service in needed_services(step.stage)))

    def at_work(step: WaitingStep) -> bool:
        return step.heartbeat_at is not None and step.heartbeat_at > latest

    fine = {step.run_id for step in steps
            if (at_work(step) if step.running else waits_on_purpose(step))}
    late = [step for step in steps if step.run_id not in fine
            and (step.running or step.due_since <= latest)]
    if not late:
        return None
    oldest = min((step.heartbeat_at or step.due_since) if step.running else step.due_since
                 for step in late)
    return Backlog(
        steps=len(late), reports=len({step.doc_id for step in late}),
        oldest_seconds=(now - oldest).total_seconds(),
        not_started=sum(not step.running and step.not_started for step in late),
        worker_gone=sum(step.running for step in late))
