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
from decimal import Decimal
from typing import Final

from sqlalchemy.ext.asyncio import AsyncSession

from fdi.modules.audit import record_audit
from fdi.modules.audit.domain.events import ActorKind, AuditPath
from fdi.modules.documents.domain.batch import BatchStatus, PauseReason
from fdi.modules.documents.models import ProcessingBatch
from fdi.modules.documents.repositories.batches import BatchRepository
from fdi.modules.documents.repositories.ocr import OcrOperationRepository

PAUSED: Final = "paused"  # as `StepYield` says it, of a pause by a person


async def batch_room(s: AsyncSession, batch_id: str) -> Decimal:
    """The limit, without what was spent and what the PDFs being read are expected to cost."""
    return await BatchRepository(s).room(batch_id)


async def estimate_inr(
    s: AsyncSession, doc_ids: Collection[str], *, page_price_inr: Decimal
) -> Decimal:
    """What OCR will still cost for these Reports. Until a PDF is sent to OCR nobody has
    counted its pages, and it is taken to have 500."""
    found = await OcrOperationRepository(s).estimates(doc_ids, page_price_inr=page_price_inr)
    return sum(found.values(), Decimal(0))


async def why_stop(s: AsyncSession, step_id: str, *, reserved: bool = False) -> str | None:
    """Why the running step may not make its next paid call, as `StepYield` says it, or None.
    Pauses its Batch if that has no room left.

    `reserved`: what the call is expected to cost is on record already, in this transaction.
    It may then use up the room, and not go beyond it."""
    batches = BatchRepository(s)
    standing = await batches.standing(step_id)
    if standing is None:
        return None
    if standing.status == BatchStatus.PAUSED:
        return _said(standing.pause_reason)
    if not reserved and standing.room_inr > 0:
        return None
    batch = await batches.lock(standing.batch_id)
    if batch is None:
        return None
    if batch.status == BatchStatus.PAUSED:
        return _said(batch.pause_reason)
    room = await batches.room(batch.id)
    if room > 0 or (reserved and room == 0):
        return None
    await _stop(batches, s, batch)
    return PauseReason.SPENDING_LIMIT.value


async def _stop(batches: BatchRepository, s: AsyncSession, batch: ProcessingBatch) -> None:
    await batches.pause_now(batch, PauseReason.SPENDING_LIMIT)
    record_audit(
        s, action="batch.paused", path=AuditPath.FILINGS, subject_type="processing_batch",
        subject_id=batch.id, user_id=None, actor_kind=ActorKind.SYSTEM,
        summary="paused a Batch at its spending limit",
        details={"reason": PauseReason.SPENDING_LIMIT.value,
                 "spending_limit_inr": str(batch.spending_limit_inr)})


def _said(pause_reason: str | None) -> str:
    return (PauseReason.SPENDING_LIMIT.value if pause_reason == PauseReason.SPENDING_LIMIT
            else PAUSED)
