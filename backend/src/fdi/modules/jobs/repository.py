"""Jobs' persistence: the API jobs themselves (`JobRepository`, T5), their
leases, the transactional outbox (S6, migration 0021; ADR-0010) and the keys of requests
that may be sent again (`IdempotencyRepository`, #231). The lease
and outbox classes live here, not in agents (R3.2): the job runner and the
outbox relay sit below the agent runtime.

A worker's writes are CONDITIONAL on the lease it holds (`lease_token`): one
that lost its lease finds its writes match no row and stops (`LeaseLost`) --
the same discipline Agent runs use.

Clock: every comparison uses the database's `now()`, never the worker's, so
two hosts with skewed clocks still agree on whose lease is stale.
"""

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

import sqlalchemy
from sqlalchemy import ColumnElement, and_, delete, func, or_, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from fdi.modules.jobs.models import ApiJob, IdempotencyKey, OutboxEventRow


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


class JobRepository:
    """api_job persistence (T5). The caller owns the transaction -- commit is
    theirs, not ours.

    Every read a ROUTE makes goes through an `_for_user` method: ownership is
    part of the lookup, not a check after it, so a route cannot fetch a job
    and forget to compare owners. `get` (unscoped) exists for the worker,
    which has no user and runs whatever it was handed.
    """

    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def create(
        self,
        *,
        job_id: str,
        user_id: str,
        kind: str,
        params: dict[str, object],
        correlation_id: str,
    ) -> ApiJob:
        job = ApiJob(
            id=job_id,
            user_id=user_id,
            kind=kind,
            status="queued",
            params=params,
            correlation_id=correlation_id,
        )
        self._s.add(job)
        await self._s.flush()
        return job

    async def get(self, job_id: str) -> ApiJob | None:
        return await self._s.get(ApiJob, job_id)

    async def get_for_user(self, job_id: str, user_id: str) -> ApiJob | None:
        stmt = select(ApiJob).where(ApiJob.id == job_id, ApiJob.user_id == user_id)
        return (await self._s.execute(stmt)).scalar_one_or_none()

    async def list_for_user(
        self, user_id: str, *, kind: str | None = None, limit: int = 50
    ) -> list[ApiJob]:
        stmt = select(ApiJob).where(ApiJob.user_id == user_id)
        if kind is not None:
            stmt = stmt.where(ApiJob.kind == kind)
        stmt = stmt.order_by(ApiJob.created_at.desc(), ApiJob.id).limit(limit)
        return list((await self._s.execute(stmt)).scalars().all())

    async def lock_submissions(self, user_id: str) -> None:
        """Serialise this user's job submissions until the transaction ends
        (T7). Without it, two parallel tabs both count zero jobs in flight
        and both pass a cap of one. A transaction-scoped advisory lock: it is
        released by the commit or rollback, so it cannot leak."""
        await self._s.execute(
            select(func.pg_advisory_xact_lock(func.hashtextextended(f"api_job:{user_id}", 0)))
        )

    async def in_flight_ids(self, user_id: str, *, stale_after_seconds: int,
                            exclude_kinds: Sequence[str] = ()) -> list[str]:
        """Ids of this user's jobs still queued or running, oldest first --
        ignoring any whose status has not moved for `stale_after_seconds`,
        which a lost worker would otherwise hold forever, and any of
        `exclude_kinds`."""
        cutoff = func.now() - sqlalchemy.literal(
            timedelta(seconds=stale_after_seconds), sqlalchemy.Interval
        )
        stmt = (
            select(ApiJob.id)
            .where(
                ApiJob.user_id == user_id,
                ApiJob.status.in_(("queued", "running")),
                ApiJob.updated_at > cutoff,
                ApiJob.kind.not_in(list(exclude_kinds)),
            )
            .order_by(ApiJob.created_at, ApiJob.id)
        )
        return list((await self._s.execute(stmt)).scalars().all())

    async def mark_running(self, job_id: str) -> None:
        await self._set(job_id, status="running")

    async def mark_succeeded(self, job_id: str, result: object) -> None:
        await self._set(job_id, status="succeeded", result=result, error=None)

    async def mark_failed(self, job_id: str, error: str) -> None:
        await self._set(job_id, status="failed", error=error)

    async def _set(self, job_id: str, **values: object) -> None:
        job = await self._s.get(ApiJob, job_id)
        if job is None:
            raise LookupError(f"job {job_id} not found")
        for name, value in values.items():
            setattr(job, name, value)
        await self._s.flush()


# --------------------------------------------------------------------------
# Requests that are sent again (#231).
# --------------------------------------------------------------------------

_LOCK_NOT_AVAILABLE = "55P03"


class KeyInUse(Exception):
    """Another request holds the key and did not finish while this one waited."""


@dataclass(frozen=True)
class KeyOwner:
    """Whose key it is, and for which route: a key means nothing outside of these."""

    user_id: str
    route: str
    key: str


@dataclass(frozen=True)
class StoredAnswer:
    request_hash: str
    status_code: int
    body: object


class IdempotencyRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def claim(
        self, owner: KeyOwner, request_hash: str, *, kept: timedelta, wait: timedelta
    ) -> StoredAnswer | None:
        """Take the key for this transaction (None), or get the answer stored for it. A
        transaction that has the key is waited for: `KeyInUse` if that takes too long, and
        this transaction can then only be rolled back. If the other one rolled back, the key
        is free.

        The stored answer's row stays locked until this transaction ends."""
        before = await self._s.scalar(select(func.current_setting("lock_timeout")))
        await self._set_lock_timeout(f"{int(wait.total_seconds() * 1000)}ms")
        new = insert(IdempotencyKey).values(
            user_id=owner.user_id, route=owner.route, key=owner.key, request_hash=request_hash)
        try:
            taken = await self._s.scalar(new.on_conflict_do_update(
                index_elements=["user_id", "route", "key"],
                set_={"request_hash": new.excluded.request_hash, "created_at": func.now(),
                      "status_code": None, "body": None},
                # Without an answer there is nothing to repeat: a route forgot to record it.
                where=or_(IdempotencyKey.created_at <= func.now() - kept,
                          IdempotencyKey.status_code.is_(None)),
            ).returning(IdempotencyKey.key))
        except DBAPIError as exc:
            if getattr(exc.orig, "sqlstate", None) == _LOCK_NOT_AVAILABLE:
                raise KeyInUse(owner.key) from exc
            raise
        await self._set_lock_timeout(before)
        if taken is not None:
            return None
        row = (await self._s.execute(
            select(IdempotencyKey.request_hash, IdempotencyKey.status_code, IdempotencyKey.body)
            .where(*_is(owner)))).one()
        return StoredAnswer(row.request_hash, row.status_code, row.body)

    async def _set_lock_timeout(self, value: str | None) -> None:
        """For this transaction."""
        await self._s.execute(select(func.set_config("lock_timeout", value, True)))

    async def answer(self, owner: KeyOwner, *, status_code: int, body: object) -> None:
        await self._s.execute(
            update(IdempotencyKey).where(*_is(owner))
            .values(status_code=status_code, body=body)
            .execution_options(synchronize_session=False))

    async def purge(self, *, kept: timedelta) -> int:
        """Forget what is past its time. Keys that a request or another relay holds are
        left for the next time, so nobody waits for this."""
        columns = (IdempotencyKey.user_id, IdempotencyKey.route, IdempotencyKey.key)
        old = (select(*columns).where(IdempotencyKey.created_at <= func.now() - kept)
               .with_for_update(skip_locked=True))
        gone = await self._s.scalars(
            delete(IdempotencyKey).where(tuple_(*columns).in_(old))
            .returning(IdempotencyKey.key).execution_options(synchronize_session=False))
        return len(gone.all())


def _is(owner: KeyOwner) -> tuple[ColumnElement[bool], ...]:
    return (IdempotencyKey.user_id == owner.user_id, IdempotencyKey.route == owner.route,
            IdempotencyKey.key == owner.key)
