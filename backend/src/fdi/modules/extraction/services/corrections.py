"""Corrections of Extracted values that Atlas has to allow (ADR-0029).

The review route only stores a `value_correction` row. The outbox relay
(`settle_corrections`) runs it as the Atlas action `financial_field.update`.
Atlas answers from its policy, usually "ask a person". Once it is allowed,
`_apply` adds the review, its Audit event and the row's `review_id` in one
transaction.

`advance` moves one correction as far as it can go now, and may be called any
number of times, by any number of relays. If FDI dies after the change
but before telling Atlas, Atlas asks for a lookup, and the row's `review_id`
is the answer.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from typing import Final

import atlas as sdk
import structlog
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from fdi.core.config import Settings
from fdi.modules.audit import company_of_read, record_audit
from fdi.modules.audit.domain.events import ActorKind, AuditPath
from fdi.modules.documents import DocumentRepository
from fdi.modules.extraction.repository import ExtractionRepository
from fdi.modules.extraction.services.runs import ExtractionService
from fdi.modules.extraction.services.views import DraftValue, ReadNotFound, RunRejected

log = structlog.get_logger(__name__)

SessionFactory = async_sessionmaker[AsyncSession]

ACTION: Final = "financial_field.update"
AGENT: Final = "fdi"
_KEY_PREFIX: Final = "extracted-value-correction:"
_SNIPPET_CHARS: Final = 1000
_BATCH: Final = 50


class CorrectionWaiting(RuntimeError):
    """Another correction of this value still waits for permission."""


class _Superseded(Exception):
    """The value was reviewed after the Invitee asked. Final."""


class _TooLate(Exception):
    """A lookup already told Atlas that this did not happen."""


def atlas_from_settings(settings: Settings) -> sdk.Atlas | None:
    if settings.atlas_endpoint is None or settings.atlas_api_key is None:
        return None
    return sdk.Atlas(settings.atlas_endpoint, api_key=settings.atlas_api_key,
                     timeout=5.0)


async def record_review_audit(
    session: AsyncSession, read_id: str, *, action: str, value: object, note: str,
    user_id: str, correction_id: str | None = None, atlas_action_id: str | None = None,
) -> None:
    details: dict[str, object] = {"review": action, "value": value, "note": note}
    if correction_id is not None:
        details |= {"correction_id": correction_id, "atlas_action_id": atlas_action_id}
    record_audit(
        session, action="extracted_value.reviewed", path=AuditPath.EXTRACTION,
        subject_type="extracted_value", subject_id=read_id,
        company_id=await company_of_read(session, read_id), user_id=user_id,
        actor_kind=ActorKind.USER, summary=f"{action} an Extracted value", details=details,
    )


async def request_correction(
    session: AsyncSession, service: ExtractionService, read_id: str, *, value: object,
    note: str, user_id: str,
) -> None:
    """Store the request, in the caller's transaction."""
    repo = ExtractionRepository(session)
    await repo.lock_read(read_id)
    read, field, _ = await service.check_review(read_id, action="corrected", value=value)
    earlier = (await repo.latest_corrections([read_id])).get(read_id)
    if earlier is not None and earlier.status == "waiting":
        raise CorrectionWaiting("a correction of this value is already waiting for approval")
    review = (await repo.latest_reviews([read_id])).get(read_id)
    current = read.value
    if review is not None and review.action != "accepted":
        current = review.value  # None once rejected
    doc = await DocumentRepository(session).get(read.doc_id)
    source = (read.provenance or {}).get("source", read.provenance or {})
    source = source if isinstance(source, Mapping) else {}
    row = await repo.add_correction(
        read_id=read_id, base_review_id=review.id if review else None, value=value,
        note=note, user_id=user_id,
        request={
            "field": field.name if field is not None else read.field_id,
            "current_value": _exact(current),
            "new_value": _exact(value),
            "value_as_read": _exact(read.value),
            "note": note,
            "report": (doc.doc_key if doc else None) or read.doc_id,
            "fiscal_year": doc.fiscal_year if doc else None,
            "page": _exact(source.get("page")),
            "quote": str(source.get("snippet") or "")[:_SNIPPET_CHARS],
            "requested_by": user_id,
        },
    )
    record_audit(
        session, action="extracted_value.correction_requested", path=AuditPath.EXTRACTION,
        subject_type="extracted_value", subject_id=read_id,
        company_id=await company_of_read(session, read_id), user_id=user_id,
        actor_kind=ActorKind.USER, summary="asked to correct an Extracted value",
        details={"correction_id": row.id, "value": value, "note": note},
    )


async def advance(factory: SessionFactory, atlas: sdk.Atlas, correction_id: str) -> bool:
    """Take one correction as far as it can go now. Never raises: the request is
    stored, so the next round tries again. False if Atlas could not be asked."""
    try:
        await _advance(factory, atlas, correction_id)
    except (sdk.AtlasUnavailableError, sdk.AuthenticationError) as exc:
        log.warning("correction.atlas_unavailable", correction_id=correction_id, error=str(exc))
        return False
    except Exception as exc:  # noqa: BLE001
        log.error("correction.failed", correction_id=correction_id, error=repr(exc))
    return True


async def _advance(factory: SessionFactory, atlas: sdk.Atlas, correction_id: str) -> None:
    async with factory() as s:
        row = await ExtractionRepository(s).correction(correction_id)
        if row is None or row.status != "waiting":
            return
        read_id, request = row.read_id, dict(row.request)
        epoch = row.epoch  # before the claim, so any lookup of it raises the number
    try:
        async with atlas.action(
            name=ACTION, operation_key=_KEY_PREFIX + correction_id, agent=AGENT,
            resource=sdk.Resource("extracted_value", read_id), input=request,
        ) as attempt:
            try:
                review_id = await _apply(
                    factory, correction_id, read_id, epoch, str(attempt.action.id))
            except _TooLate:
                attempt.mark_not_applied(reason="Started too late", retriable=True)
            except (_Superseded, RunRejected, DraftValue, ReadNotFound) as exc:
                attempt.mark_not_applied(reason=str(exc), retriable=False)
                await _refuse(factory, correction_id, str(exc), str(attempt.action.id))
            else:
                attempt.mark_applied(provider_reference=review_id)
    except (sdk.ActionDeniedError, sdk.ActionRejectedError, sdk.ActionFailedError) as refused:
        reason = refused.action.state_reason or f"Atlas says {refused.action.state}"
        await _refuse(factory, correction_id, reason, str(refused.action.id))
    except sdk.ActionNotRunnableError as waiting:
        # An approver has to decide, another process is at it, or the outcome
        # of an attempt is still being looked up.
        async with factory() as s:
            if row := await ExtractionRepository(s).correction(correction_id, lock=True):
                row.action_id = str(waiting.action.id)
                await s.commit()


async def _apply(
    factory: SessionFactory, correction_id: str, read_id: str, epoch: int, action_id: str
) -> str:
    """The change, and the proof of it, in one transaction. The value is locked before its
    correction, as a deletion does."""
    async with factory() as s:
        repo = ExtractionRepository(s)
        await repo.lock_read(read_id)
        row = await repo.correction(correction_id, lock=True)
        if row is None:
            raise _Superseded("the Report was deleted")
        if row.review_id is not None:
            return row.review_id
        if row.epoch != epoch or row.status != "waiting":
            raise _TooLate
        latest = (await repo.latest_reviews([row.read_id])).get(row.read_id)
        if (latest.id if latest else None) != row.base_review_id:
            raise _Superseded("the value was reviewed again after this was requested")
        service = ExtractionService(s, row.user_id)
        await service.check_review(row.read_id, action="corrected", value=row.value)
        review = await repo.add_review(read_id=row.read_id, action="corrected",
                                       value=row.value, note=row.note, user_id=row.user_id)
        row.status, row.review_id, row.action_id = "applied", review.id, action_id
        await record_review_audit(
            s, row.read_id, action="corrected", value=row.value, note=row.note,
            user_id=row.user_id, correction_id=row.id, atlas_action_id=action_id)
        review_id = review.id
        await s.commit()
    return review_id


async def _refuse(
    factory: SessionFactory, correction_id: str, reason: str, action_id: str
) -> None:
    async with factory() as s:
        row = await ExtractionRepository(s).correction(correction_id, lock=True)
        if row is not None and row.status == "waiting":
            row.status, row.reason, row.action_id = "refused", reason, action_id
            await s.commit()


class CorrectionLookup:
    """What became of a correction whose outcome Atlas does not know
    (`atlas.ProviderLookup`)."""

    # `find` itself makes sure that nothing can still happen, so there is no wait.
    absence_proven_after: timedelta | None = timedelta(0)

    def __init__(self, factory: SessionFactory) -> None:
        self._factory = factory

    async def find(self, action: sdk.Action, idempotency_key: str) -> str | None:
        async with self._factory() as s:
            row = await ExtractionRepository(s).correction(
                action.operation_key.removeprefix(_KEY_PREFIX), lock=True)
            if row is None:
                # Its Report was deleted. That proves neither answer.
                raise LookupError("the correction no longer exists")
            if row.review_id is None:
                row.epoch += 1
                await s.commit()
            return row.review_id


async def settle_corrections(factory: SessionFactory, atlas: sdk.Atlas) -> None:
    """Finish what can be finished: lost outcomes, then waiting corrections."""
    lookups = {ACTION: CorrectionLookup(factory)}
    try:
        for _ in range(_BATCH):
            if not await atlas.look_up_next(lookups):
                break
    except sdk.AtlasError as exc:
        log.warning("correction.lookup_failed", error=str(exc))
        return
    async with factory() as s:
        waiting = await ExtractionRepository(s).waiting_corrections(limit=_BATCH)
    for correction_id in waiting:
        if not await advance(factory, atlas, correction_id):
            return
        async with factory() as s:
            await ExtractionRepository(s).mark_checked(correction_id)
            await s.commit()


def _exact(value: object) -> object:
    """Atlas takes no fractional numbers, because they do not compare exactly."""
    if isinstance(value, Mapping):
        return {str(k): _exact(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_exact(v) for v in value]
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, float) or (type(value) is int and abs(value) >= 2**53):
        return str(value)
    return value
