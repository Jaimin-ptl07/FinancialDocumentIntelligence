"""The open steps and the services as they stand, for admins and alerts to look at
(`QueueRepository`). It takes no lock, and what it returns has no technical text but
`ServiceRow.error`. Every time here is the database's."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.modules.documents.models import ServiceHealth, StageRun, StageStatus
from fdi.modules.documents.repositories.batches import due_since, held_back, in_batch


@dataclass(frozen=True)
class WaitingStep:
    """A queued or running step. `due_since`: since when it could have run. `available_at`:
    when it may be sent next. `failed_to_start`: it has the error of a try to start it, which
    stays after an outage too."""

    run_id: str
    doc_id: str
    stage: str
    running: bool
    due_since: datetime
    available_at: datetime | None
    heartbeat_at: datetime | None
    failed_to_start: bool
    in_batch: bool = False


@dataclass(frozen=True)
class ServiceRow:
    service: str
    unavailable_since: datetime | None
    retry_at: datetime | None
    error: str | None


class QueueRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def open_steps(self) -> Sequence[WaitingStep]:
        """Without what a Batch holds back: that waits for an admin. At its spending limit that
        is every step that may have to pay, also before it was tried."""
        rows = await self._s.execute(
            select(StageRun.processing_run_id, StageRun.doc_id, StageRun.stage_name,
                   StageRun.status == StageStatus.RUNNING,
                   due_since(), StageRun.available_at, StageRun.heartbeat_at,
                   StageRun.error.is_not(None), in_batch())
            .where(StageRun.processing_run_id.is_not(None),
                   or_(StageRun.status == StageStatus.RUNNING,
                       and_(StageRun.status == StageStatus.QUEUED, ~held_back(or_may_pay=True)))))
        return [WaitingStep(*columns) for columns in rows]

    async def last_starts(self) -> dict[str, datetime]:
        """When a worker last took a step, by stage."""
        rows = await self._s.execute(
            select(StageRun.stage_name, func.max(StageRun.started_at))
            .where(StageRun.processing_run_id.is_not(None))
            .group_by(StageRun.stage_name))
        return {stage: at for stage, at in rows if at is not None}

    async def services(self) -> dict[str, ServiceRow]:
        """Those that have failed at least once."""
        rows = await self._s.execute(
            select(ServiceHealth.service, ServiceHealth.unavailable_since,
                   ServiceHealth.retry_at, ServiceHealth.last_error))
        return {row.service: row for row in (ServiceRow(*columns) for columns in rows)}
