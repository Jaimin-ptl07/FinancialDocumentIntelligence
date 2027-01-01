"""The circuit breakers, one row per outside service (`HealthRepository`; E2 spec §5.3).
Every time here is the database's.

A change locks the service's row, which Reports share, so the order of locks is: the
Report's, the step's row, and then this one. Whoever holds it takes no further lock that
another Report can hold, but for other services' rows and, last of all, that of its Batch,
touches only rows of its own Report and commits, so nobody waits for it longer than that
takes. A transaction that changes
several takes them in the order of their names, as the dispatcher does for all the steps
it sent. It holds the rows of those steps meanwhile; no end of a step waits for them once
it has a service's row."""

from datetime import datetime
from typing import Final

import structlog
from sqlalchemy import ColumnElement, and_, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.modules.documents.domain.health import (
    LONGEST_RETRY_AFTER,
    STEP_SERVICE,
    BreakerRules,
    BreakerState,
    HealthView,
    Opening,
    Service,
    after_failure,
)
from fdi.modules.documents.models import ServiceHealth, StageRun, StageStatus
from fdi.modules.documents.repositories.batches import due_since, held_back

log = structlog.get_logger(__name__)

_NOW: Final = func.clock_timestamp()


def _seconds(seconds: float) -> ColumnElement[object]:
    return func.make_interval(0, 0, 0, 0, 0, 0, seconds)


class HealthRepository:
    def __init__(self, session: AsyncSession, rules: BreakerRules) -> None:
        self._s, self._rules = session, rules

    async def succeeded(self, service: Service, *, step_id: str | None = None) -> None:
        """A step that the service served is done: failures are counted from zero, and the
        test this step was is passed. While the service is away any other step's success
        says nothing: it may be from before."""
        await self._close(or_(
            and_(ServiceHealth.state == BreakerState.CLOSED, ServiceHealth.failures > 0),
            _is_test(step_id)), service, step_id)

    async def passed(self, service: Service, step_id: str) -> None:
        """The service answered this step, which is not done yet. That ends its test, and
        does not undo the failures of others: it may still fail as they did."""
        await self._close(_is_test(step_id), service, step_id)

    async def unproved(self, service: Service, step_id: str) -> None:
        """This step ended, and never found out whether the service is there. If it was the
        test, another step is, after the same wait."""
        row = await self._lock(service, _is_test(step_id))
        if row is None:
            return
        row.state, row.test_step_id = BreakerState.OPEN, None
        row.retry_at = _NOW + _seconds(row.cooldown_seconds or self._rules.first_cooldown)
        await self._s.flush()

    async def _close(
        self, condition: ColumnElement[bool], service: Service, step_id: str | None
    ) -> None:
        row = await self._lock(service, condition)
        if row is None:
            return
        if row.state != BreakerState.CLOSED:
            log.warning("service.breaker_closed", service=service.value, step_id=step_id,
                        unavailable_since=_iso(row.unavailable_since))
        row.state, row.failures = BreakerState.CLOSED, 0
        row.retry_at = row.cooldown_seconds = row.unavailable_since = row.test_step_id = None
        await self._s.flush()

    async def _lock(
        self, service: Service, condition: ColumnElement[bool]
    ) -> ServiceHealth | None:
        row: ServiceHealth | None = await self._s.scalar(
            select(ServiceHealth).where(ServiceHealth.service == service, condition)
            .with_for_update().execution_options(populate_existing=True))
        return row

    async def failed(
        self, service: Service, *, retry_after: float | None, error: str,
        step_id: str | None = None,
    ) -> bool:
        """The service was away for this step. True when it counts as away now."""
        await self._s.execute(
            insert(ServiceHealth).values(service=service).on_conflict_do_nothing())
        row = (await self._s.scalars(
            select(ServiceHealth).where(ServiceHealth.service == service)
            .with_for_update().execution_options(populate_existing=True))).one()
        row.last_error = error.replace("\x00", "")  # which a Postgres text column refuses
        if row.state == BreakerState.CLOSED:
            row.failures += 1
            opening = after_failure(self._rules, failures=row.failures, tested_after=None,
                                    asked=retry_after)
            if opening is not None:
                row.unavailable_since = _NOW
                self._open(row, opening)
        elif row.state == BreakerState.TESTING and step_id and row.test_step_id == step_id:
            opening = after_failure(
                self._rules, failures=row.failures, asked=retry_after,
                tested_after=row.cooldown_seconds or self._rules.first_cooldown)
            assert opening is not None  # a failed test always opens it again
            self._open(row, opening)
        elif row.state == BreakerState.OPEN and retry_after:
            # A step that was at work when it opened. What the service asks for still holds.
            row.retry_at = func.greatest(
                ServiceHealth.retry_at, _NOW + _seconds(min(retry_after, LONGEST_RETRY_AFTER)))
        away = row.state != BreakerState.CLOSED
        await self._s.flush()
        return away

    def _open(self, row: ServiceHealth, opening: Opening) -> None:
        log.warning(
            "service.breaker_opened" if row.state == BreakerState.CLOSED
            else "service.still_unavailable",
            service=row.service, failures=row.failures, next_test_in=opening.test_in,
            error=row.last_error)
        row.state, row.test_step_id = BreakerState.OPEN, None
        row.cooldown_seconds = opening.cooldown
        row.retry_at = _NOW + _seconds(opening.test_in)

    async def blocked(self) -> dict[Service, HealthView]:
        """The services that are away. Takes no lock."""
        rows = await self._s.execute(
            select(ServiceHealth.service, ServiceHealth.test_step_id, self._test_due())
            .where(ServiceHealth.state != BreakerState.CLOSED))
        return {Service(service): HealthView(test_step_id, bool(due))
                for service, test_step_id, due in rows}

    async def take_test(self, service: Service, step_id: str) -> bool:
        """Let this step try the service. False if it is back, or another step tries it."""
        row = await self._lock(service, self._test_due())
        if row is None:
            return False
        row.state, row.test_step_id = BreakerState.TESTING, step_id
        await self._s.flush()
        return True

    def _test_due(self) -> ColumnElement[bool]:
        """A test ends with its step, however that ended: one that lost its worker, or
        never reached one, was given back or was deleted must not leave the service on
        test for ever."""
        under_way = select(StageRun.id).where(
            StageRun.id == ServiceHealth.test_step_id,
            or_(StageRun.status == StageStatus.RUNNING,
                and_(StageRun.status == StageStatus.QUEUED,
                     StageRun.dispatched_at > _NOW - _seconds(self._rules.test_lost_after))),
        ).correlate(ServiceHealth).exists()
        return or_(
            and_(ServiceHealth.state == BreakerState.OPEN, ServiceHealth.retry_at <= _NOW),
            and_(ServiceHealth.state == BreakerState.TESTING, ~under_way))

    async def waited_out(self, step_id: str | None = None) -> list[tuple[str, str, str]]:
        """(id, Report, why) of the queued steps, or of this one, that have waited for one
        service for as long as an outage may last. A step that was queued later than the
        service went away has waited since then, and one that its Batch holds back waits
        for that and for no service.

        Only between two tests: if nobody tried the service for a while (the relay or
        RabbitMQ was away, or the breakers were off), it may be back, and a test goes first."""
        latest_start = _NOW - _seconds(self._rules.longest_outage)
        needs_it = or_(
            ServiceHealth.service == Service.OBJECT_STORE,
            *(and_(ServiceHealth.service == service, StageRun.stage_name == stage)
              for stage, service in STEP_SERVICE.items()))
        query = (
            select(StageRun.id, StageRun.doc_id, ServiceHealth.service,
                   ServiceHealth.unavailable_since, ServiceHealth.last_error)
            .select_from(StageRun).join(ServiceHealth, needs_it)
            .where(ServiceHealth.state == BreakerState.OPEN, ServiceHealth.retry_at > _NOW,
                   ServiceHealth.unavailable_since <= latest_start,
                   StageRun.processing_run_id.is_not(None),
                   StageRun.status == StageStatus.QUEUED, ~held_back(or_may_pay=True),
                   due_since() <= latest_start)
            .order_by(StageRun.created_at, StageRun.id, ServiceHealth.service))
        if step_id is not None:
            query = query.where(StageRun.id == step_id)
        found: dict[str, tuple[str, str, str]] = {}
        for id_, doc_id, service, since, error in await self._s.execute(query):
            found.setdefault(id_, (id_, doc_id, f"{service} has been unavailable since "
                                                f"{_iso(since)}; last error: {error}"))
        return list(found.values())


def _is_test(step_id: str | None) -> ColumnElement[bool]:
    return and_(ServiceHealth.state == BreakerState.TESTING,
                ServiceHealth.test_step_id == step_id)


def _iso(at: datetime | None) -> str | None:
    return at.isoformat(timespec="seconds") if at is not None else None
