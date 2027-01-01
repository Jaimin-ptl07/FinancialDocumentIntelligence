"""The PDFs sent to OCR and what they cost (`OcrOperationRepository`; E2 spec §6.2). The
caller owns the transaction, and holds the Report's lock (`lock_document`)."""

from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Final

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.modules.documents.models import OcrOperation
from fdi.modules.documents.repositories.steps import INR_PLACES, StepRepository
from fdi.modules.usage import UsageRepository

# What a PDF whose pages cannot be counted is taken to have (spec §7).
ASSUMED_PAGES: Final = 500
# Microsoft keeps a result for a day, from the submission or from the end of the reading:
# its pages disagree, so the earlier one counts.
RESULT_KEPT: Final = timedelta(hours=24)


class OcrState(StrEnum):
    SUBMITTING = "submitting"
    ACCEPTED = "accepted"
    COLLECTED = "collected"
    UNCERTAIN = "uncertain"
    EXPIRED = "expired"


_OPEN: Final = (OcrState.SUBMITTING, OcrState.ACCEPTED)
_LOST: Final = (OcrState.UNCERTAIN, OcrState.EXPIRED)


class OcrOperationRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def open(self, doc_id: str) -> OcrOperation | None:
        """The Report's operation that has not ended; at most one exists."""
        found: OcrOperation | None = await self._s.scalar(
            select(OcrOperation)
            .where(OcrOperation.doc_id == doc_id, OcrOperation.state.in_(_OPEN))
            .execution_options(populate_existing=True))
        return found

    async def too_old(self, operation: OcrOperation) -> bool:
        """Whether Azure may have deleted the result, by the database's clock."""
        now: datetime = (await self._s.execute(select(func.clock_timestamp()))).scalar_one()
        return operation.submitted_at < now - RESULT_KEPT

    async def begin(
        self, operation_id: str, *, doc_id: str, stage_run_id: str, pages: int | None,
        page_price_inr: Decimal, azure_model: str,
    ) -> None:
        """Nothing if it is there: an earlier try was committed and its reply was lost."""
        if await self._s.get(OcrOperation, operation_id) is not None:
            return
        now = func.clock_timestamp()
        self._s.add(OcrOperation(
            id=operation_id, doc_id=doc_id, stage_run_id=stage_run_id, pages=pages,
            state=OcrState.SUBMITTING, page_price_inr=page_price_inr, azure_model=azure_model,
            submitted_at=now, updated_at=now))
        await self._s.flush()

    async def accepted(self, operation_id: str, token: str) -> None:
        await self._update(operation_id, state=OcrState.ACCEPTED, token=token)

    async def read(self, operation_id: str, pages: int) -> None:
        """Azure has read the PDF, which has so many pages."""
        await self._update(operation_id, pages=pages)

    async def discard(self, operation_id: str) -> None:
        """Nothing came of it, and nothing was charged."""
        await self._s.execute(
            delete(OcrOperation)
            .where(OcrOperation.id == operation_id, OcrOperation.state.in_(_OPEN))
            .execution_options(synchronize_session=False))

    async def end(
        self, operation: OcrOperation, state: OcrState, *, run_id: str,
        correlation_id: str | None,
    ) -> None:
        """Close an open operation and count its charge. The token is not needed any more."""
        await self.charge(operation, run_id=run_id, correlation_id=correlation_id,
                          uncertain=state is not OcrState.COLLECTED)
        operation.state, operation.token = state, None
        await self._s.flush()

    async def charge(
        self, operation: OcrOperation, *, run_id: str, correlation_id: str | None,
        uncertain: bool,
    ) -> None:
        """Count what the operation costs: in the usage ledger, and in the total of the
        Processing run. Once only, however often this is called. If the result of one that
        was counted as an estimate comes after all, the ledger gets the real pages; the
        cost of that run stays as it was."""
        usage = UsageRepository(self._s)
        pages = ASSUMED_PAGES if operation.pages is None else operation.pages
        if await usage.has_ocr_usage(operation.id):
            if not uncertain:
                await usage.confirm_ocr_usage(operation.id, page_count=pages)
            return
        took = operation.updated_at - operation.submitted_at
        await usage.record_ocr_usage(
            operation.id, doc_id=operation.doc_id, stage_run_id=operation.stage_run_id,
            correlation_id=correlation_id, page_count=pages,
            azure_model=operation.azure_model,
            duration_ms=int(took.total_seconds() * 1000), uncertain=uncertain)
        await StepRepository(self._s).add_cost(
            run_id, (pages * operation.page_price_inr).quantize(INR_PLACES))

    async def charge_unfinished(
        self, doc_id: str, *, run_id: str, correlation_id: str | None
    ) -> None:
        """The `ocr` step stops: count what Azure may still have, as nobody may ever ask for
        its result. The operation stays open, for whoever does."""
        operation = await self.open(doc_id)
        if operation is not None:
            await self.charge(operation, run_id=run_id, correlation_id=correlation_id,
                              uncertain=True)

    async def charge_before_deletion(self, doc_id: str) -> None:
        """The Report is being deleted: count what Azure may still have of it, in the
        Processing run that sent it. Nobody will ask for the result."""
        operation = await self.open(doc_id)
        if operation is None:
            return
        sent_by = await StepRepository(self._s).get_step(operation.stage_run_id)
        if sent_by is not None and sent_by.processing_run_id is not None:
            await self.charge(operation, run_id=sent_by.processing_run_id,
                              correlation_id=sent_by.correlation_id, uncertain=True)

    async def lost_count(self, doc_id: str) -> int:
        """How many PDFs were sent for the Report with no result to show for it, since a
        person last asked for `ocr` with Retry."""
        return await self._s.scalar(
            select(func.count()).select_from(OcrOperation)
            .where(OcrOperation.doc_id == doc_id, OcrOperation.state.in_(_LOST),
                   ~OcrOperation.repeat_allowed)) or 0

    async def allow_repeat(self, doc_id: str) -> None:
        """A person accepts that OCR may be paid for again: what was sent until now does not
        count against the limit any more."""
        await self._s.execute(
            update(OcrOperation)
            .where(OcrOperation.doc_id == doc_id, ~OcrOperation.repeat_allowed)
            .values(repeat_allowed=True)
            .execution_options(synchronize_session=False))

    async def _update(self, operation_id: str, **values: object) -> None:
        await self._s.execute(
            update(OcrOperation)
            .where(OcrOperation.id == operation_id, OcrOperation.state.in_(_OPEN))
            .values(updated_at=func.clock_timestamp(), **values)
            .execution_options(synchronize_session=False))
