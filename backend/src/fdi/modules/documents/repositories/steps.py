"""Processing runs and their queued steps (`StepRepository`; E2 spec §4). The caller
owns the transaction, and holds the Report's lock (`RegistryRepository.lock_document`)
around every read it bases a write on."""

import uuid
from collections.abc import Mapping, Sequence

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.modules.documents.models import ProcessingRun, StageRun, StageStatus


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
    ) -> ProcessingRun:
        run = ProcessingRun(
            id=str(uuid.uuid4()), doc_id=doc_id, filename=filename, from_stage=from_stage,
            plan=list(plan), requested_by=requested_by, retry_of=retry_of,
            correlation_id=correlation_id or None,
        )
        self._s.add(run)
        await self._s.flush()
        return run

    async def close_run(
        self, run: ProcessingRun, outcome: str, gaps: Mapping[str, object] | None = None
    ) -> None:
        run.finished_at, run.outcome = func.clock_timestamp(), outcome
        run.gaps = dict(gaps) if gaps else None
        await self._s.flush()

    async def queue_step(
        self,
        *,
        run_id: str,
        doc_id: str,
        stage: str,
        attempt: int = 1,
        delay_seconds: float = 0,
        correlation_id: str = "",
    ) -> str:
        """Owe one attempt at `stage`, to start no sooner than `delay_seconds` from
        now by the database's clock. Returns the new row's id."""
        step_id = str(uuid.uuid4())
        now = func.clock_timestamp()
        self._s.add(StageRun(
            id=step_id, processing_run_id=run_id, doc_id=doc_id, stage_name=stage,
            status=StageStatus.QUEUED, attempt=attempt, correlation_id=correlation_id or None,
            created_at=now, updated_at=now,
            available_at=now + func.make_interval(0, 0, 0, 0, 0, 0, delay_seconds),
        ))
        await self._s.flush()
        return step_id

    async def request_rerun(self, step: StageRun) -> None:
        step.rerun_requested = True
        await self._s.flush()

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
