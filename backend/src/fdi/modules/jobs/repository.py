"""Persistence for API-job leases and the transactional outbox (S6,
migration 0021; ADR-0010). Cut out of `fdi.platform.db.agent_repository`
(R3.2): the job runner and the outbox relay sit below the agent runtime.

A worker's writes are CONDITIONAL on the lease it holds (`lease_token`): one
that lost its lease finds its writes match no row and stops (`LeaseLost`) --
the same discipline Agent runs use.

Clock: every comparison uses the database's `now()`, never the worker's, so
two hosts with skewed clocks still agree on whose lease is stale.
"""

import uuid
from collections.abc import Mapping, Sequence
from datetime import datetime

from sqlalchemy import ColumnElement, and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from fdi.platform.db.models import ApiJob, OutboxEventRow


class LeaseLost(Exception):
    """This worker no longer holds the run's (or job's) lease: another
    delivery resumed it, or it was cancelled/finished elsewhere. Stop
    without writing anything else."""


def stale_heartbeat(
    column: InstrumentedAttribute[datetime | None], seconds: int
) -> ColumnElement[bool]:
    """The lease's heartbeat is absent or older than `seconds` (database clock)."""
    return or_(
        column.is_(None),
        column < func.now() - func.make_interval(0, 0, 0, 0, 0, 0, seconds),
    )


# --------------------------------------------------------------------------
# API job leases -- the same claim/renew discipline, on `api_job`.
# --------------------------------------------------------------------------


class JobLeaseRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def claim(self, job_id: str, *, lease_token: str, stale_seconds: int) -> bool:
        res = (await self._s.execute(
            update(ApiJob)
            .where(ApiJob.id == job_id,
                   or_(ApiJob.status == "queued",
                       and_(ApiJob.status == "running", stale_heartbeat(ApiJob.heartbeat_at,
                                                               stale_seconds))))
            .values(status="running", lease_token=lease_token, heartbeat_at=func.now())
            .returning(ApiJob.id)
        )).first()
        return res is not None

    async def renew(self, job_id: str, lease_token: str) -> None:
        res = await self._s.execute(
            update(ApiJob)
            .where(ApiJob.id == job_id, ApiJob.lease_token == lease_token,
                   ApiJob.status == "running")
            .values(heartbeat_at=func.now())
        )
        if res.rowcount != 1:  # type: ignore[attr-defined]
            raise LeaseLost(job_id)

    async def stale_running(self, *, stale_seconds: int, limit: int = 100) -> list[ApiJob]:
        """Jobs a lost worker left running. Ask jobs are excluded: their
        Agent run is what is resumed."""
        rows = await self._s.scalars(
            select(ApiJob)
            .where(ApiJob.status == "running", ApiJob.kind != "ask",
                   ApiJob.heartbeat_at.is_not(None),
                   stale_heartbeat(ApiJob.heartbeat_at, stale_seconds))
            .order_by(ApiJob.heartbeat_at)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        return list(rows)


# --------------------------------------------------------------------------
# The outbox (ADR-0010).
# --------------------------------------------------------------------------


class OutboxRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def add(self, topic: str, payload: Mapping[str, object]) -> str:
        """Owe one message. Call inside the transaction that creates what the
        message names, so the two commit or vanish together."""
        event_id = str(uuid.uuid4())
        self._s.add(OutboxEventRow(id=event_id, topic=topic, payload=dict(payload), attempts=0))
        await self._s.flush()
        return event_id

    async def lock_unsent(
        self, *, limit: int, ids: Sequence[str] | None = None
    ) -> list[OutboxEventRow]:
        """Unsent, due rows, locked for this transaction. SKIP LOCKED lets
        two relays (or a relay and the API's fast path) share the backlog
        without either publishing a row the other is publishing."""
        stmt = (
            select(OutboxEventRow)
            .where(OutboxEventRow.published_at.is_(None),
                   OutboxEventRow.available_at <= func.now())
        )
        if ids is not None:
            stmt = stmt.where(OutboxEventRow.id.in_(tuple(ids)))
        rows = await self._s.scalars(
            stmt.order_by(OutboxEventRow.available_at, OutboxEventRow.created_at)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        return list(rows)

    async def mark_published(self, event_id: str) -> None:
        await self._s.execute(
            update(OutboxEventRow).where(OutboxEventRow.id == event_id)
            .values(published_at=func.now(), attempts=OutboxEventRow.attempts + 1,
                    last_error=None)
        )

    async def mark_failed(self, event_id: str, error: str, *, retry_in_seconds: int) -> None:
        await self._s.execute(
            update(OutboxEventRow).where(OutboxEventRow.id == event_id)
            .values(attempts=OutboxEventRow.attempts + 1, last_error=error[:2000],
                    available_at=func.now()
                    + func.make_interval(0, 0, 0, 0, 0, 0, retry_in_seconds))
        )

    async def has_unsent(self, topic: str, key: str, value: str) -> bool:
        """Whether a message for this target is already owed (the stale
        sweep must not pile up re-dispatches of one run)."""
        found = await self._s.scalar(
            select(OutboxEventRow.id).where(
                OutboxEventRow.topic == topic, OutboxEventRow.published_at.is_(None),
                OutboxEventRow.payload[key].astext == value,
            ).limit(1)
        )
        return found is not None

    async def backlog(self) -> int:
        return int(await self._s.scalar(
            select(func.count()).select_from(OutboxEventRow)
            .where(OutboxEventRow.published_at.is_(None))
        ) or 0)
