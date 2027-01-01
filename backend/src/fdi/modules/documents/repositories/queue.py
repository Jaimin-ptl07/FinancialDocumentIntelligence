"""The open steps and the services as they stand, for admins and alerts to look at
(`QueueRepository`). It takes no lock, and what it returns has no technical text but
`ServiceRow.error`. Every time here is the database's."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.modules.documents.models import ServiceHealth, StageRun, StageStatus


@dataclass(frozen=True)
class WaitingStep:
    """A queued or running step. `due_since`: when it was first due. `available_at`: when it
    may be sent next. `not_started`: the last try to start it failed."""

    run_id: str
    doc_id: str
    stage: str
    running: bool
    due_since: datetime
    available_at: datetime | None
    heartbeat_at: datetime | None
    not_started: bool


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
        rows = await self._s.execute(
            select(StageRun.processing_run_id, StageRun.doc_id, StageRun.stage_name,
                   StageRun.status == StageStatus.RUNNING,
                   func.coalesce(StageRun.owed_since, StageRun.available_at, StageRun.created_at),
                   StageRun.available_at, StageRun.heartbeat_at, StageRun.error.is_not(None))
            .where(StageRun.processing_run_id.is_not(None),
                   StageRun.status.in_((StageStatus.QUEUED, StageStatus.RUNNING))))
        return [WaitingStep(*columns) for columns in rows]

    async def services(self) -> dict[str, ServiceRow]:
        """Those that have failed at least once."""
        rows = await self._s.execute(
            select(ServiceHealth.service, ServiceHealth.unavailable_since,
                   ServiceHealth.retry_at, ServiceHealth.last_error))
        return {row.service: row for row in (ServiceRow(*columns) for columns in rows)}
