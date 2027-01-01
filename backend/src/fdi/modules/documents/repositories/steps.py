"""Processing runs and their steps (`StepRepository`; E2 spec §4). The caller
owns the transaction, and holds the Report's lock (`RegistryRepository.lock_document`)
around every read it bases a write on.

A worker's writes to a running step are conditional on the lease token it claimed
the step with (ADR-0010): one that lost its lease matches no row and gets
`LeaseLost`. Every time here is the database's, never the worker's."""

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Final

from sqlalchemy import delete, extract, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.modules.documents.domain.batch import NEEDS_INR, PauseReason
from fdi.modules.documents.domain.health import PAID_STAGES
from fdi.modules.documents.domain.lanes import Lane
from fdi.modules.documents.models import ProcessingRun, StageRun, StageStatus
from fdi.modules.documents.repositories.batches import BatchRepository, due_since, in_batch
from fdi.modules.documents.repositories.dispatch import lock_for_all
from fdi.modules.jobs import LeaseLost

# The shortest and the longest wait before a step that could not be started is sent again.
START_RETRY_SECONDS: Final = (30, 900)


@dataclass(frozen=True)
class ClaimedStep:
    id: str
    run_id: str
    doc_id: str
    stage: str
    attempt: int
    correlation_id: str


INR_PLACES: Final = Decimal("0.0001")  # processing_run.cost_inr is numeric(12,4)


class StepRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def get_run(self, run_id: str) -> ProcessingRun | None:
        """As committed now, not as this session first saw it."""
        return await self._s.get(ProcessingRun, run_id, populate_existing=True)

    async def open_run(self, doc_id: str) -> ProcessingRun | None:
        """The Report's Processing run that has not finished; at most one exists."""
        run: ProcessingRun | None = await self._s.scalar(
            select(ProcessingRun)
            .where(ProcessingRun.doc_id == doc_id, ProcessingRun.finished_at.is_(None))
            .execution_options(populate_existing=True)
        )
        return run

    async def create_run(
        self,
        *,
        doc_id: str,
        filename: str | None,
        from_stage: str,
        plan: Sequence[str],
        requested_by: str | None = None,
        retry_of: str | None = None,
        correlation_id: str = "",
        batch_id: str | None = None,
    ) -> ProcessingRun:
        run = ProcessingRun(
            id=str(uuid.uuid4()), doc_id=doc_id, filename=filename, from_stage=from_stage,
            plan=list(plan), requested_by=requested_by, retry_of=retry_of,
            correlation_id=correlation_id or None, batch_id=batch_id,
            batch_doc_id=doc_id if batch_id is not None else None,
        )
        self._s.add(run)
        await self._s.flush()
        return run

    async def close_run(
        self, run: ProcessingRun, outcome: str, gaps: Mapping[str, object] | None = None
    ) -> None:
        """And its Batch, if this was the last run that one waited for. That takes the last
        lock there is, so services' rows are locked before this."""
        run.finished_at, run.outcome = func.clock_timestamp(), outcome
        run.gaps = dict(gaps) if gaps else None
        await self._s.flush()
        if run.batch_id is not None:
            await BatchRepository(self._s).finish_if_done(run.batch_id)

    async def remove_run(self, run: ProcessingRun) -> None:
        """Take back a run of which nothing has started."""
        await self._s.execute(
            delete(StageRun).where(StageRun.processing_run_id == run.id)
            .execution_options(synchronize_session=False))
        await self._s.delete(run)
        await self._s.flush()

    async def add_cost(self, run_id: str, inr: Decimal) -> None:
        """Count a charge in the run's total, together with the record of that charge."""
        await self._s.execute(
            update(ProcessingRun).where(ProcessingRun.id == run_id)
            .values(cost_inr=ProcessingRun.cost_inr + inr)
            .execution_options(synchronize_session=False))

    async def queue_step(
        self,
        *,
        run_id: str,
        doc_id: str,
        stage: str,
        attempt: int = 1,
        delay_seconds: float = 0,
        correlation_id: str = "",
        owed_since: datetime | None = None,
    ) -> str:
        """Owe one attempt at `stage`, to start no sooner than `delay_seconds` from
        now by the database's clock. Returns the new row's id. `owed_since`: when the
        attempt before it was due, if that one does not count."""
        step_id = str(uuid.uuid4())
        now = func.clock_timestamp()
        self._s.add(StageRun(
            id=step_id, processing_run_id=run_id, doc_id=doc_id, stage_name=stage,
            status=StageStatus.QUEUED, attempt=attempt, correlation_id=correlation_id or None,
            created_at=now, updated_at=now, owed_since=owed_since,
            available_at=now + func.make_interval(0, 0, 0, 0, 0, 0, delay_seconds),
        ))
        await self._s.flush()
        return step_id

    async def request_rerun(self, step: StageRun) -> None:
        step.rerun_requested = True
        await self._s.flush()

    async def make_due(self, step: StageRun) -> None:
        """Have a queued step that waits for its time sent at once. Somebody asked for it,
        perhaps after removing what was in its way, so its attempts count from one. What
        an outage holds up is due already; it may wait as long as that again."""
        now = func.clock_timestamp()
        await self._s.execute(
            update(StageRun)
            .where(StageRun.id == step.id, StageRun.status == StageStatus.QUEUED,
                   StageRun.available_at > now)
            .values(available_at=now, dispatched_at=None, attempt=1, updated_at=now)
            .execution_options(synchronize_session=False))
        await self._update_queued(step.id, owed_since=now)

    async def owed_longer_than(self, step_id: str, seconds: float) -> bool:
        """Whether the step has been due for so long, with the attempts before it that an
        outage ended."""
        return bool(await self._s.scalar(select(
            due_since() <= func.clock_timestamp() - func.make_interval(0, 0, 0, 0, 0, 0, seconds))
            .where(StageRun.id == step_id)))

    async def retry_series(self, run_id: str, stage: str) -> list[StageRun]:
        """The attempts at a step since it was last queued for another reason than a
        failure, newest first: a retry is numbered one higher than the attempt before."""
        rows = await self._s.scalars(
            select(StageRun)
            .where(StageRun.processing_run_id == run_id, StageRun.stage_name == stage)
            .order_by(StageRun.created_at.desc(), StageRun.id.desc())
            .execution_options(populate_existing=True))
        series: list[StageRun] = []
        for row in rows:
            series.append(row)
            if row.attempt <= 1:
                break
        return series

    async def failures(self, run_id: str, kind: str) -> Sequence[StageRun]:
        """Every attempt of this run that failed in this way."""
        return list(await self._s.scalars(
            select(StageRun)
            .where(StageRun.processing_run_id == run_id, StageRun.error_kind == kind,
                   StageRun.status == StageStatus.FAILED)
            .order_by(StageRun.created_at)
            .execution_options(populate_existing=True)))

    async def latest_attempts(self, run_id: str) -> dict[str, StageRun]:
        """The newest attempt at each step of this run, by step name."""
        rows = await self._s.scalars(
            select(StageRun)
            .where(StageRun.processing_run_id == run_id)
            .distinct(StageRun.stage_name)
            .order_by(StageRun.stage_name, StageRun.created_at.desc(), StageRun.id.desc())
            .execution_options(populate_existing=True)
        )
        return {row.stage_name: row for row in rows}

    async def last_attempt_before(self, run_id: str, doc_id: str, stage: str) -> StageRun | None:
        """The Report's last attempt at the step in another run than this one."""
        last: StageRun | None = await self._s.scalar(
            select(StageRun)
            .where(StageRun.doc_id == doc_id, StageRun.stage_name == stage,
                   StageRun.processing_run_id.is_distinct_from(run_id))
            .order_by(StageRun.created_at.desc(), StageRun.id.desc()).limit(1))
        return last

    async def get_step(self, step_id: str) -> StageRun | None:
        return await self._s.get(StageRun, step_id, populate_existing=True)

    async def unsend(self, step_id: str) -> None:
        """Have a queued step sent again: its message was delivered and not used."""
        await self._update_queued(step_id, dispatched_at=None)

    async def wait_for_service(self, step_id: str, error: str) -> None:
        """`unsend` for a step that could not be started because a service is away. It is
        due at once, and the breaker says when that is. `error` says why until then."""
        await self._update_queued(step_id, dispatched_at=None, error=error.replace("\x00", ""))

    async def stop_queued(self, step_id: str, *, kind: str, error: str) -> None:
        """End a queued step without an attempt."""
        await self._update_queued(
            step_id, status=StageStatus.FAILED, error_kind=kind, error=error.replace("\x00", ""),
            # It is given up on the inputs there are now, and not for older ones.
            started_at=func.clock_timestamp())

    async def _update_queued(self, step_id: str, **values: object) -> None:
        await self._s.execute(
            update(StageRun)
            .where(StageRun.id == step_id, StageRun.status == StageStatus.QUEUED)
            .values(updated_at=func.clock_timestamp(), **values)
            .execution_options(synchronize_session=False))

    async def lock_queued(self, step_id: str) -> bool:
        """Lock the step's row, waiting for a dispatcher that is sending it. False if it
        is no longer queued."""
        return await self._s.scalar(
            select(StageRun.id)
            .where(StageRun.id == step_id, StageRun.status == StageStatus.QUEUED)
            .with_for_update()) is not None

    async def lock_claims(self, name: str) -> None:
        """One claim at a time, until the transaction ends."""
        await lock_for_all(self._s, f"claim:{name}")

    async def count_running(self, lane: Lane, *, of_batches: bool = False) -> int:
        """In this lane, over every Report or those processed in a Batch, and as committed
        now: call it after `lock_claims`."""
        query = select(func.count()).select_from(StageRun).where(
            StageRun.processing_run_id.is_not(None), StageRun.status == StageStatus.RUNNING)
        if lane.azure is not None:
            paid = StageRun.stage_name.in_(sorted(PAID_STAGES))
            query = query.where(paid if lane.azure else ~paid)
        return await self._s.scalar(query.where(in_batch()) if of_batches else query) or 0

    async def claim(self, step_id: str, token: str) -> ClaimedStep | None:
        """Start a queued step that is due, under the lease `token`. None if there is
        no such step: another delivery took it, or it is gone.

        Call it under the Report's lock: `started_at` says which results of other
        steps this one can have read."""
        now = func.clock_timestamp()
        row = (await self._s.execute(
            update(StageRun)
            .where(StageRun.id == step_id, StageRun.status == StageStatus.QUEUED,
                   StageRun.processing_run_id.is_not(None),
                   or_(StageRun.available_at.is_(None), StageRun.available_at <= now))
            .values(status=StageStatus.RUNNING, lease_token=token, started_at=now,
                    heartbeat_at=now, updated_at=now, error=None, error_kind=None,
                    gaps=None)
            .returning(StageRun.processing_run_id, StageRun.doc_id, StageRun.stage_name,
                       StageRun.attempt, StageRun.correlation_id)
            .execution_options(synchronize_session=False)
        )).one_or_none()
        if row is None:
            return None
        run_id, doc_id, stage, attempt, correlation_id = row
        return ClaimedStep(step_id, run_id, doc_id, stage, attempt, correlation_id or "")

    async def record_input(
        self, step_id: str, token: str, *, stage_version: int, input_hash: str
    ) -> None:
        """What this attempt is made from, known once it is claimed."""
        await self._update_running(
            step_id, token, stage_version=stage_version, input_hash=input_hash)

    async def renew(self, step_id: str, token: str) -> None:
        await self._update_running(step_id, token, heartbeat_at=func.clock_timestamp())

    async def check_lease(self, step_id: str, token: str) -> None:
        """`LeaseLost` unless the step is running under this lease. It takes no lock on
        the row, which the lease's renewals need."""
        if await self._s.scalar(
                select(StageRun.id).where(
                    StageRun.id == step_id, StageRun.lease_token == token,
                    StageRun.status == StageStatus.RUNNING)) is None:
            raise LeaseLost(step_id)

    async def finish(
        self, step_id: str, token: str, *, output_hash: str, artifact_key: str,
        gaps: Mapping[str, object] | None = None,
    ) -> bool:
        """Record the result. False if this lease had already recorded it: an earlier
        commit succeeded although its reply was lost. What was written along with that
        finish was committed too, so the caller must not write it again."""
        if not artifact_key:
            raise ValueError(f"step {step_id} finished without a stored result")
        try:
            await self._update_running(
                step_id, token, status=StageStatus.DONE, output_hash=output_hash,
                artifact_key=artifact_key, gaps=dict(gaps) if gaps else None)
        except LeaseLost:
            if await self._ended_as(step_id, token, StageStatus.DONE):
                return False
            raise
        return True

    async def give_back(
        self, step_id: str, token: str, *, has_to_pay: bool = False,
        needs_inr: Decimal | None = None,
    ) -> None:
        """Have a running step wait again, as if this attempt had not begun. Whoever asked
        for it once more while it ran is served by the attempt that follows. `has_to_pay`:
        its Batch is at its spending limit, and holds it back from now on (`held_back`).
        `needs_inr`: what the PDF costs that it was to send."""
        await self._update_running(
            step_id, token, status=StageStatus.QUEUED, lease_token=None, started_at=None,
            heartbeat_at=None, dispatched_at=None, rerun_requested=False,
            error_kind=PauseReason.SPENDING_LIMIT if has_to_pay else None,
            gaps={NEEDS_INR: str(needs_inr)} if has_to_pay and needs_inr is not None else None)

    async def fail(self, step_id: str, token: str | None, *, kind: str, error: str) -> bool:
        """Record why the step ended; `error` is the technical text, for admins only.
        False as for `finish`.

        Without a token it ends a step whose worker is lost, and takes the lease from
        that worker. The caller must then hold the row's lock since it found the lease
        stale, or a renewal in between would be ignored."""
        values: dict[str, object] = {
            "status": StageStatus.FAILED, "error_kind": kind,
            "error": error.replace("\x00", ""),  # which a Postgres text column refuses
        }
        if token is None:
            values["lease_token"] = None
        try:
            await self._update_running(step_id, token, **values)
        except LeaseLost:
            if token is not None and await self._ended_as(step_id, token, StageStatus.FAILED):
                return False
            raise
        return True

    async def postpone(self, step_id: str, error: str) -> bool:
        """Keep a step that could not be started queued, to be sent again later: after as
        long as it has been due by now, so the waits double, within `START_RETRY_SECONDS`.
        `error` says why until it is claimed. False if it is no longer queued.

        `available_at` moves each time; `owed_since` keeps when the step was first due."""
        now = func.clock_timestamp()
        shortest, longest = START_RETRY_SECONDS
        since = due_since()
        wait = func.least(longest, func.greatest(shortest, extract("epoch", now - since)))
        return await self._s.scalar(
            update(StageRun)
            .where(StageRun.id == step_id, StageRun.status == StageStatus.QUEUED)
            .values(error=error.replace("\x00", ""), dispatched_at=None, updated_at=now,
                    owed_since=since,
                    available_at=now + func.make_interval(0, 0, 0, 0, 0, 0, wait))
            .returning(StageRun.id).execution_options(synchronize_session=False)) is not None

    async def _update_running(self, step_id: str, token: str | None, **values: object) -> None:
        query = update(StageRun).where(
            StageRun.id == step_id, StageRun.status == StageStatus.RUNNING)
        if token is not None:
            query = query.where(StageRun.lease_token == token)
        updated = await self._s.scalar(
            query.values(updated_at=func.clock_timestamp(), **values)
            .returning(StageRun.id).execution_options(synchronize_session=False))
        if updated is None:
            raise LeaseLost(step_id)

    async def _ended_as(self, step_id: str, token: str, status: StageStatus) -> bool:
        return await self._s.scalar(
            select(StageRun.id).where(StageRun.id == step_id, StageRun.lease_token == token,
                                      StageRun.status == status)) is not None
