"""The PDFs sent to OCR and what they cost (`OcrOperationRepository`; E2 spec §6.2). The
caller owns the transaction, and holds the Report's lock (`lock_document`)."""

from collections.abc import Collection
from datetime import datetime
from decimal import Decimal
from typing import Final

from sqlalchemy import ColumnElement, Text, and_, cast, delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from fdi.modules.documents.domain.ocr_operation import (
    ASSUMED_PAGES,
    OPEN_STATES,
    RESULT_KEPT,
    OcrState,
    estimated_inr,
)
from fdi.modules.documents.models import OcrOperation, ProcessingRun, StageRun, StageStatus
from fdi.modules.documents.repositories.steps import INR_PLACES, StepRepository
from fdi.modules.usage import UsageRepository, ocr_counted

_LOST: Final = (OcrState.UNCERTAIN, OcrState.EXPIRED)


def _read_again() -> ColumnElement[bool]:
    """Whether the open run of a `stage_run` row's Report is to read its PDF, or is at it."""
    ocr = aliased(StageRun)
    begun = select(ocr.id).where(
        ocr.processing_run_id == ProcessingRun.id, ocr.stage_name == "ocr")
    under_way = begun.where(ocr.status.in_((StageStatus.QUEUED, StageStatus.RUNNING)))
    return (
        select(ProcessingRun.id)
        .where(ProcessingRun.doc_id == StageRun.doc_id, ProcessingRun.finished_at.is_(None),
               or_(under_way.correlate(ProcessingRun).exists(),
                   and_(cast(ProcessingRun.requested_steps, Text).like('%"ocr"%'),
                        ~begun.correlate(ProcessingRun).exists())))
        .correlate(StageRun).exists())


class OcrOperationRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def open(self, doc_id: str) -> OcrOperation | None:
        """The Report's operation that has not ended; at most one exists."""
        found: OcrOperation | None = await self._s.scalar(
            select(OcrOperation)
            .where(OcrOperation.doc_id == doc_id, OcrOperation.state.in_(OPEN_STATES))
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
            .where(OcrOperation.id == operation_id, OcrOperation.state.in_(OPEN_STATES))
            .execution_options(synchronize_session=False))

    async def end(self, operation: OcrOperation, state: OcrState) -> None:
        """Close an open operation and count its charge. The token is not needed any more."""
        await self.charge(operation, uncertain=state is not OcrState.COLLECTED)
        operation.state, operation.token = state, None
        await self._s.flush()

    async def charge(self, operation: OcrOperation, *, uncertain: bool) -> None:
        """Count what the operation costs, in the usage ledger and in the total of the
        Processing run that sent the PDF, whoever collects the result. Once only, however
        often this is called. If the result of one that was counted as an estimate comes
        after all, both get what its real pages cost."""
        usage = UsageRepository(self._s)
        sent_by = await StepRepository(self._s).get_step(operation.stage_run_id)
        pages = ASSUMED_PAGES if operation.pages is None else operation.pages
        counted = await usage.ocr_pages(operation.id)
        if counted is None:
            took = operation.updated_at - operation.submitted_at
            await usage.record_ocr_usage(
                operation.id, doc_id=operation.doc_id, stage_run_id=operation.stage_run_id,
                correlation_id=sent_by.correlation_id if sent_by is not None else None,
                page_count=pages, azure_model=operation.azure_model,
                duration_ms=int(took.total_seconds() * 1000), uncertain=uncertain)
        elif uncertain:
            return
        else:
            await usage.confirm_ocr_usage(operation.id, page_count=pages)
        if sent_by is not None and sent_by.processing_run_id is not None:
            await StepRepository(self._s).add_cost(
                sent_by.processing_run_id,
                ((pages - (counted or 0)) * operation.page_price_inr).quantize(INR_PLACES))

    async def charge_unfinished(self, doc_id: str) -> None:
        """The `ocr` step stops, or the Report is being deleted: count what Azure may still
        have, as nobody may ever ask for its result. The operation stays open, for whoever
        does."""
        operation = await self.open(doc_id)
        if operation is not None:
            await self.charge(operation, uncertain=True)

    async def estimates(
        self, doc_ids: Collection[str], *, page_price_inr: Decimal
    ) -> dict[str, Decimal]:
        """What reading the PDF of each of these Reports will still cost, by what is on
        record. Nothing if it was read and is not to be read again, or is being read and was
        counted. The pages are those counted when the PDF was last sent: before that nobody
        has, and it is taken to have `ASSUMED_PAGES`."""
        if not doc_ids:
            return {}
        found = dict.fromkeys(doc_ids, estimated_inr(None, page_price_inr))
        sent = await self._s.execute(
            select(OcrOperation.doc_id, OcrOperation.state, OcrOperation.pages,
                   OcrOperation.page_price_inr, ocr_counted(OcrOperation.id.expression))
            .where(OcrOperation.doc_id.in_(list(doc_ids)))
            .order_by(OcrOperation.submitted_at, OcrOperation.id))
        for doc_id, state, pages, price, counted in sent:  # the last of each Report counts
            reading = state in OPEN_STATES
            found[doc_id] = (Decimal(0) if reading and counted
                             else estimated_inr(pages, price if reading else page_price_inr))
        read = await self._s.scalars(
            select(StageRun.doc_id).where(
                StageRun.doc_id.in_(list(doc_ids)), StageRun.stage_name == "ocr",
                StageRun.status == StageStatus.DONE, ~_read_again()).distinct())
        return found | dict.fromkeys(read, Decimal(0))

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
            .where(OcrOperation.id == operation_id, OcrOperation.state.in_(OPEN_STATES))
            .values(updated_at=func.clock_timestamp(), **values)
            .execution_options(synchronize_session=False))
