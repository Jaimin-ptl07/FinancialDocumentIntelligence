"""The `llm_eval_run` rows of the eval job (registry R4; spec
docs/superpowers/specs/2026-12-02-prompt-model-registry-design.md sec 5.4).

llmops owns the table: the gate reads an eval's verdict from it and the
registry's admin API shows its progress. The job that runs the eval
(evaluation's `llm_eval`) sits above every module it runs, so it reads and
writes these rows only through this class (R10.1, Task 18). Every statement
is the one the job ran inline before, in the same session and the same order.
The caller owns the transaction: nothing here commits.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.modules.llmops.models import LlmEvalRun
from fdi.modules.llmops.services.registry.gate import (
    ABANDONED,
    UNFINISHED,
    eval_past_deadline,
)


class LlmEvalRunRepository:
    """`llm_eval_run` reads and writes for the eval job. The caller owns the
    transaction."""

    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    # --- reads -----------------------------------------------------------

    async def get(self, eval_id: str) -> LlmEvalRun | None:
        return await self._s.get(LlmEvalRun, eval_id)

    async def get_for_update(self, eval_id: str) -> LlmEvalRun | None:
        """The row, locked FOR UPDATE until the caller's transaction ends."""
        return (await self._s.scalars(select(LlmEvalRun).where(LlmEvalRun.id == eval_id)
                                      .with_for_update())).first()

    async def first_unfinished_id(self) -> str | None:
        """The id of an eval still queued or running, or None."""
        return (await self._s.scalars(select(LlmEvalRun.id).where(
            LlmEvalRun.status.in_(UNFINISHED)).limit(1))).first()

    async def lock_past_deadline(self) -> list[LlmEvalRun]:
        """Every eval still queued or running past `EVAL_DEADLINE_SECONDS`,
        locked FOR UPDATE (re-read, so a row another transaction just finished
        is seen as finished)."""
        return list((await self._s.scalars(
            select(LlmEvalRun).where(LlmEvalRun.status.in_(UNFINISHED), eval_past_deadline())
            .with_for_update().execution_options(populate_existing=True))).all())

    # --- writes ----------------------------------------------------------

    async def add(self, *, id: str, kind: str, draft_row_id: str, operation: str,
                  plan: dict[str, object], status: str, include_judge: bool,
                  estimate_inr: Decimal, api_job_id: str, created_by: str) -> LlmEvalRun:
        """Insert a new eval run and flush it."""
        run = LlmEvalRun(
            id=id, kind=kind, draft_row_id=draft_row_id, operation=operation, plan=plan,
            status=status, include_judge=include_judge, estimate_inr=estimate_inr,
            api_job_id=api_job_id, created_by=created_by)
        self._s.add(run)
        await self._s.flush()
        return run

    def mark_running(self, row: LlmEvalRun) -> None:
        row.status = "running"

    def set_versions(self, row: LlmEvalRun, versions: dict[str, object]) -> None:
        row.versions = versions

    def mark_abandoned(self, row: LlmEvalRun, *, finished_at: datetime) -> None:
        """Failed without a verdict: the eval ran past its deadline."""
        row.status, row.verdict, row.error = "failed", None, ABANDONED
        row.finished_at = finished_at

    def mark_finished(self, row: LlmEvalRun, *, status: str, verdict: dict[str, object],
                      scores: dict[str, object], report_key: str, cost_inr: Decimal,
                      finished_at: datetime) -> None:
        """The eval's verdict, scores, report and cost."""
        row.status, row.verdict, row.scores = status, verdict, scores
        row.report_key, row.cost_inr = report_key, cost_inr
        row.error, row.finished_at = None, finished_at

    def mark_failed(self, row: LlmEvalRun, *, error: str, cost_inr: Decimal,
                    finished_at: datetime) -> None:
        """Failed without a verdict, with what the eval billed so far."""
        row.status, row.verdict, row.error = "failed", None, error
        row.cost_inr, row.finished_at = cost_inr, finished_at
