"""A Batch stops before it spends more than its limit (E2 spec §7).

Two places ask, and both end up here: `PaidCalls`, before each question to a model, and
`OcrOperations`, when it notes that it sends a PDF. Nothing else may.

- A question is asked while there is any room. What it costs is known only afterwards, so
  the workers that run steps of the Batch may each pass the limit by the one call they are
  in.
- Reading a PDF is one large charge, and what it costs is known. So that is set aside first:
  the operation is on record, and then the Batch's row is locked to see whether it still
  fits. Two workers cannot both take the last of the room.

Reaching the limit pauses the Batch, once and in the transaction that says so to the step.
Locks: the Batch's row comes last, as everywhere (`repositories/batches.py`). An everyday
step touches no Batch."""

from collections.abc import Collection
from dataclasses import dataclass
from decimal import ROUND_DOWN, ROUND_UP, Decimal
from typing import Final

from sqlalchemy.ext.asyncio import AsyncSession

from fdi.modules.audit import record_audit
from fdi.modules.audit.domain.events import ActorKind, AuditPath
from fdi.modules.documents.domain.batch import BatchRefused, BatchStatus, PauseReason
from fdi.modules.documents.models import ProcessingBatch
from fdi.modules.documents.repositories.batches import BatchRepository
from fdi.modules.documents.repositories.ocr import OcrOperationRepository
from fdi.modules.documents.repositories.steps import INR_PLACES

PAUSED: Final = "paused"  # as `StepYield` says it, of a pause by a person
_CENT: Final = Decimal("0.01")


@dataclass(frozen=True)
class PdfCost:
    """Of a PDF that is about to be sent. `pages`: None if they cannot be counted."""

    pages: int | None
    inr: Decimal


async def missing_inr(s: AsyncSession, batch_ids: Collection[str]) -> dict[str, Decimal]:
    """By how much the limit of a Batch must be raised before it has the money to go on:
    for the smallest PDF that did not fit, or at all. Without those that have it."""
    batches, found = BatchRepository(s), dict[str, Decimal]()
    if batch_ids:
        pdfs = await batches.waiting_pdfs(batch_ids)
        for batch_id, room in (await batches.rooms(batch_ids)).items():
            if short := _short(room, pdfs.get(batch_id)):
                found[batch_id] = short
    return found


def _short(room: Decimal, pdf: Decimal | None) -> Decimal | None:
    """Rounded up, so that it is enough. A question needs some room, however little."""
    short = (pdf or Decimal(0)) - room
    if room <= 0:
        short = max(short, _CENT - room)
    return short.quantize(_CENT, ROUND_UP) if short > 0 else None


class LimitReached(BatchRefused):
    """The Batch has no room under its spending limit to go on with, by `missing_inr`."""

    def __init__(self, missing: Decimal, *, limit: Decimal, room: Decimal, pdf: Decimal | None,
                 to: str) -> None:
        self.missing_inr = missing
        if pdf is not None and room > 0:
            text = (f"The next PDF is expected to cost INR {pdf.quantize(_CENT, ROUND_UP):,}, "
                    f"and the Batch has INR {room.quantize(_CENT, ROUND_DOWN):,} left under "
                    f"its limit of INR {limit:,.2f}.")
        else:
            used = (limit - room).quantize(_CENT, ROUND_UP)
            text = (f"The Batch has used INR {used:,} of its limit of INR {limit:,.2f}, with "
                    f"the PDFs that are being read now.")
        enough = (limit + missing).quantize(_CENT, ROUND_UP)
        super().__init__(f"{text} Raise the limit to INR {enough:,} to {to}.")


async def expect_room(s: AsyncSession, batch: ProcessingBatch, *, to: str) -> None:
    """Raises `LimitReached` if the Batch would stop at once. Call it with the Batch locked."""
    batches = BatchRepository(s)
    room = (await batches.rooms([batch.id]))[batch.id]
    pdf = (await batches.waiting_pdfs([batch.id])).get(batch.id)
    if missing := _short(room, pdf):
        raise LimitReached(missing, limit=batch.spending_limit_inr, room=room, pdf=pdf, to=to)


async def estimates_inr(
    s: AsyncSession, batch_ids: Collection[str], *, page_price_inr: Decimal
) -> dict[str, Decimal]:
    """What OCR will still cost in each of these Batches. Until a PDF is sent to OCR nobody
    has counted its pages, and it is taken to have 500."""
    unfinished = await BatchRepository(s).unfinished_reports(batch_ids)
    found = await OcrOperationRepository(s).estimates(
        {doc_id for doc_ids in unfinished.values() for doc_id in doc_ids},
        page_price_inr=page_price_inr)
    return {batch_id: sum((found[doc_id] for doc_id in doc_ids), Decimal(0))
            for batch_id, doc_ids in unfinished.items()}


async def why_stop(
    s: AsyncSession, step_id: str, *, pdf: PdfCost | None = None
) -> str | None:
    """Why the running step may not make its next paid call, as `StepYield` says it, or None.
    Pauses its Batch if that has no room left.

    `pdf`: the call is to read this one, and what it costs is set aside already, in this
    transaction. It may then use up the room, and not go beyond it."""
    batches = BatchRepository(s)
    standing = await batches.standing(step_id)
    if standing is None:
        return None
    if standing.status == BatchStatus.PAUSED:
        return _said(standing.pause_reason)
    if pdf is None and standing.room_inr > 0:
        return None
    batch = await batches.lock(standing.batch_id)
    if batch is None:
        return None
    if batch.status == BatchStatus.PAUSED:
        return _said(batch.pause_reason)
    room = (await batches.rooms([batch.id]))[batch.id]
    if room > 0 or (pdf is not None and room == 0):
        return None
    await _stop(batches, s, batch, room, pdf)
    return PauseReason.SPENDING_LIMIT.value


async def _stop(
    batches: BatchRepository, s: AsyncSession, batch: ProcessingBatch, room: Decimal,
    pdf: PdfCost | None,
) -> None:
    await batches.pause_now(batch, PauseReason.SPENDING_LIMIT)
    details: dict[str, object] = {
        "reason": PauseReason.SPENDING_LIMIT.value,
        "spending_limit_inr": _inr(batch.spending_limit_inr),
        "room_inr": _inr(room + (pdf.inr if pdf is not None else 0))}
    if pdf is not None:
        details |= {"pages": pdf.pages, "needed_inr": _inr(pdf.inr)}
    record_audit(
        s, action="batch.paused", path=AuditPath.FILINGS, subject_type="processing_batch",
        subject_id=batch.id, user_id=None, actor_kind=ActorKind.SYSTEM,
        summary="paused a Batch at its spending limit", details=details)


def _inr(amount: Decimal) -> str:
    return str(amount.quantize(INR_PLACES))


def _said(pause_reason: str | None) -> str:
    return (PauseReason.SPENDING_LIMIT.value if pause_reason == PauseReason.SPENDING_LIMIT
            else PAUSED)
