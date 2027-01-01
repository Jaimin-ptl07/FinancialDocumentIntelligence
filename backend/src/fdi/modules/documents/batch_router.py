"""`/api/v1/batches`: an admin has Reports processed together (E2 spec §4.1, §9).

Every route is for admins only, and every change is recorded in the Audit log with it."""

from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Response, status
from fastapi.encoders import jsonable_encoder
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.core.config import get_settings
from fdi.infrastructure.db.engine import SessionDep
from fdi.modules.audit import audited, record_audit
from fdi.modules.audit.domain.events import ActorKind, AuditPath
from fdi.modules.documents.batch_schemas import (
    MAX_REPORTS_AT_ONCE,
    REPORTS_PER_PAGE,
    BatchDetailOut,
    BatchFailureOut,
    BatchIn,
    BatchListOut,
    BatchOut,
    BatchPatchIn,
    BatchReportOut,
    BatchReportsIn,
    BatchReportsOut,
    OutcomesOut,
    RefusedReportOut,
)
from fdi.modules.documents.dependencies import (
    DispatcherDep,
    ReportStatusesDep,
    ResolverDep,
)
from fdi.modules.documents.domain.batch import BatchStatus, PauseReason
from fdi.modules.documents.presenters import no_report, retry_refusals
from fdi.modules.documents.repositories.batches import (
    BatchReport,
    BatchRepository,
    BatchRow,
    BatchTotals,
)
from fdi.modules.documents.schemas import ProcessingOut, RetryIn
from fdi.modules.documents.services import batches as service
from fdi.modules.documents.services.ocr_operations import OcrSettings
from fdi.modules.documents.services.report_retry import AcceptedCost
from fdi.modules.documents.services.report_statuses import ReportStatuses
from fdi.modules.documents.services.spending import estimates_inr, missing_inr
from fdi.modules.identity import AdminUserDep
from fdi.modules.jobs import IdempotencyDep
from fdi.observability.correlation import CorrelationIdDep

router = APIRouter(prefix="/batches", tags=["batches"])

_SUBJECT = "processing_batch"


@contextmanager
def _problems() -> Iterator[None]:
    """What a Batch cannot do, as HTTP errors."""
    try:
        yield
    except (service.NoSuchBatch, service.NoSuchReport) as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except service.LimitReached as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, {
            "message": str(exc), "reason": PauseReason.SPENDING_LIMIT.value,
            "more_needed_inr": float(exc.missing_inr)}) from exc
    except service.BatchRefused as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc


@router.post("", status_code=status.HTTP_201_CREATED, response_model=BatchDetailOut)
@audited("batch.created")
async def create_batch(
    body: BatchIn, session: SessionDep, statuses: ReportStatusesDep, user_id: AdminUserDep,
    idempotency: IdempotencyDep,
) -> BatchDetailOut | Response:
    """A draft without Reports. Nothing is processed until it is started."""
    if (again := await idempotency.replay(session, body)) is not None:
        return again.response()
    batch_id = await service.create_batch(
        session, name=body.name, owner_id=user_id, spending_limit_inr=body.spending_limit_inr)
    _audit(session, "batch.created", batch_id, user_id, f"created the Batch {body.name}",
           {"name": body.name, "spending_limit_inr": str(body.spending_limit_inr)})
    created = await batch_detail(session, statuses, batch_id)
    await idempotency.record(session, status_code=status.HTTP_201_CREATED, body=created)
    await session.commit()
    return created


@router.get("", response_model=BatchListOut)
async def list_batches(
    session: SessionDep, user_id: AdminUserDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 50, offset: Annotated[int, Query(ge=0)] = 0,
) -> BatchListOut:
    """Newest first."""
    batches = BatchRepository(session)
    page, total = await batches.page(limit=limit, offset=offset)
    totals = await batches.totals([batch.id for batch in page])
    money = await _money(session, page)
    return BatchListOut(total=total, batches=[
        BatchOut(**_fields(b, totals[b.id], money[b.id])) for b in page])


@router.get("/{batch_id}", response_model=BatchDetailOut)
async def get_batch(
    batch_id: str, session: SessionDep, statuses: ReportStatusesDep, user_id: AdminUserDep,
    limit: Annotated[int, Query(ge=1, le=MAX_REPORTS_AT_ONCE)] = REPORTS_PER_PAGE,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> BatchDetailOut:
    """The Batch, and `limit` of its Reports from `offset` on, in the order they were added.
    The answer to every change of it has the first of them."""
    return await batch_detail(session, statuses, batch_id, limit=limit, offset=offset)


@router.patch("/{batch_id}", response_model=BatchDetailOut)
@audited("batch.changed")
async def change_batch(
    batch_id: str, body: BatchPatchIn, session: SessionDep, statuses: ReportStatusesDep,
    user_id: AdminUserDep,
) -> BatchDetailOut:
    with _problems():
        await service.change_batch(session, batch_id, name=body.name,
                                   spending_limit_inr=body.spending_limit_inr)
    changed = {key: str(value) for key, value in body.model_dump(exclude_none=True).items()}
    _audit(session, "batch.changed", batch_id, user_id,
           f"changed {' and '.join(sorted(changed))} of a Batch", changed)
    await session.commit()
    return await batch_detail(session, statuses, batch_id)


@router.post("/{batch_id}/reports", response_model=BatchReportsOut)
@audited("batch.reports_added")
async def add_reports(
    batch_id: str, body: BatchReportsIn, session: SessionDep, resolver: ResolverDep,
    dispatcher: DispatcherDep, correlation_id: CorrelationIdDep, user_id: AdminUserDep,
) -> BatchReportsOut:
    """Add Reports FDI holds already: the Batch makes only what they lack. A Report that
    lacks nothing or is being processed is refused with the reason, and the others are
    added; 409 if that leaves none."""
    with _problems():
        result = await service.add_reports(
            session, resolver, batch_id, body.doc_ids, requested_by=user_id,
            correlation_id=correlation_id)
    refused = [RefusedReportOut(doc_id=r.doc_id, reason=r.reason) for r in result.refused]
    if not result.doc_ids:
        raise HTTPException(status.HTTP_409_CONFLICT, {
            "message": " ".join(dict.fromkeys(r.reason for r in refused)),
            "refused": jsonable_encoder(refused)})
    _audit(session, "batch.reports_added", batch_id, user_id,
           f"added {len(result.doc_ids)} Report(s) to a Batch",
           {"doc_ids": list(result.doc_ids), "refused": [r.doc_id for r in refused]})
    await session.commit()
    await dispatcher.flush()
    return BatchReportsOut(added=list(result.doc_ids), refused=refused)


@router.delete("/{batch_id}/reports/{doc_id}", status_code=status.HTTP_204_NO_CONTENT)
@audited("batch.report_removed")
async def remove_report(
    batch_id: str, doc_id: str, session: SessionDep, user_id: AdminUserDep
) -> Response:
    """Take a Report out of a Batch that has not started. The Report itself stays."""
    with _problems():
        await service.remove_report(session, batch_id, doc_id)
    _audit(session, "batch.report_removed", batch_id, user_id, "took a Report out of a Batch",
           {"doc_id": doc_id})
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{batch_id}/reports/{doc_id}/retry", status_code=status.HTTP_202_ACCEPTED,
    response_model=ProcessingOut)
@audited("batch.report_retried")
async def retry_report(
    batch_id: str, doc_id: str, session: SessionDep, resolver: ResolverDep,
    dispatcher: DispatcherDep, statuses: ReportStatusesDep, correlation_id: CorrelationIdDep,
    user_id: AdminUserDep, idempotency: IdempotencyDep, body: RetryIn | None = None,
) -> ProcessingOut | Response:
    """Ask again for what failed or is missing in a Report of the Batch, with the Batch's
    money. A finished Batch runs again; a paused one stays paused.

    The cost is accepted, and a 409 gives its `reason`, as for
    `POST /reports/{id}/processing/retry`. It is none of the day's retries. A finished Batch
    at its spending limit is not opened again for what costs money: `spending_limit`."""
    agreed = body or RetryIn()
    if (again := await idempotency.replay(session, agreed)) is not None:
        return again.response()
    with _problems(), retry_refusals(doc_id, passing=(
            service.NoSuchBatch, service.NoSuchReport, service.LimitReached)):
        retry = await service.retry_report(
            session, resolver, statuses, batch_id, doc_id, user_id=user_id,
            accepted=AcceptedCost(agreed.accepted_cost_inr, agreed.accept_unknown_cost),
            correlation_id=correlation_id)
    if retry.steps:
        _audit(session, "batch.report_retried", batch_id, user_id,
               "retried a Report of a Batch",
               {"doc_id": doc_id, "processing_run_id": retry.run_id,
                "steps": list(retry.steps), "expected_cost_inr": retry.cost.inr})
    shown = (await statuses.of(
        session, [doc_id], for_batch=batch_id, outside=retry.outside)).get(doc_id)
    if shown is None:
        raise no_report(doc_id)
    await idempotency.record(session, status_code=status.HTTP_202_ACCEPTED, body=shown)
    await session.commit()
    if retry.steps:
        await dispatcher.flush()
    return shown


@router.post("/{batch_id}/start", response_model=BatchDetailOut)
@audited("batch.started")
async def start_batch(
    batch_id: str, session: SessionDep, statuses: ReportStatusesDep, dispatcher: DispatcherDep,
    user_id: AdminUserDep, idempotency: IdempotencyDep,
) -> BatchDetailOut | Response:
    if (again := await idempotency.replay(session, None)) is not None:
        return again.response()
    with _problems():
        await service.start_batch(session, batch_id)
    _audit(session, "batch.started", batch_id, user_id, "started a Batch")
    # While the Batch is locked. Nobody waits for it: none of its steps has run yet.
    started = await batch_detail(session, statuses, batch_id)
    await idempotency.record(session, status_code=status.HTTP_200_OK, body=started)
    await session.commit()
    await dispatcher.flush()
    return started


@router.post("/{batch_id}/pause", response_model=BatchDetailOut)
@audited("batch.paused")
async def pause_batch(
    batch_id: str, session: SessionDep, statuses: ReportStatusesDep, user_id: AdminUserDep
) -> BatchDetailOut:
    """No further step starts. What is running finishes, but for a step that asks a model:
    it stops after the call it is in, and goes on from there once the Batch is resumed. Of a
    Batch at its spending limit this also holds back what costs nothing."""
    with _problems():
        at_limit = await service.pause_batch(session, batch_id)
    _audit(session, "batch.paused", batch_id, user_id,
           "paused a Batch that had stopped at its spending limit" if at_limit
           else "paused a Batch",
           {"reason": PauseReason.PERSON.value, "was_at_limit": at_limit})
    await session.commit()
    return await batch_detail(session, statuses, batch_id)


@router.post("/{batch_id}/resume", response_model=BatchDetailOut)
@audited("batch.resumed")
async def resume_batch(
    batch_id: str, session: SessionDep, statuses: ReportStatusesDep, dispatcher: DispatcherDep,
    user_id: AdminUserDep,
) -> BatchDetailOut:
    """409 with the reason `spending_limit` while the limit leaves no money to go on with, or
    not enough for the next PDF. `more_needed_inr` says how much is missing.
    A Batch that a person had paused is not refused then: it stays `paused`, with the reason
    `spending_limit`, and what costs nothing goes on."""
    with _problems():
        missing = await service.resume_batch(session, batch_id)
    if missing is None:
        _audit(session, "batch.resumed", batch_id, user_id, "resumed a Batch")
    else:
        _audit(session, "batch.resumed", batch_id, user_id,
               "ended the pause of a Batch, which now waits at its spending limit",
               {"pause_reason": PauseReason.SPENDING_LIMIT.value,
                "more_needed_inr": str(missing)})
    await session.commit()
    await dispatcher.flush()
    return await batch_detail(session, statuses, batch_id)


def _audit(
    session: AsyncSession, action: str, batch_id: str, user_id: str, summary: str,
    details: Mapping[str, object] | None = None,
) -> None:
    record_audit(
        session, action=action, path=AuditPath.FILINGS, subject_type=_SUBJECT,
        subject_id=batch_id, user_id=user_id, actor_kind=ActorKind.USER, summary=summary,
        details=dict(details or {}))


async def batch_detail(
    session: AsyncSession, statuses: ReportStatuses, batch_id: str, *,
    limit: int = REPORTS_PER_PAGE, offset: int = 0,
) -> BatchDetailOut:
    """Of its Reports one page: what a Retry of each would cost may take a file to tell."""
    batches = BatchRepository(session)
    batch = await batches.get(batch_id)
    if batch is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"no Batch {batch_id}")
    totals = (await batches.totals([batch_id]))[batch_id]
    money = (await _money(session, [batch]))[batch_id]
    reports = (await batches.reports(batch_id))[offset:offset + limit]
    shown = await statuses.of(
        session, [r.doc_id for r in reports if r.doc_id is not None], for_batch=batch_id)
    return BatchDetailOut(**_fields(batch, totals, money), reports=[
        _report(r, shown.get(r.doc_id or "")) for r in reports])


@dataclass(frozen=True)
class _Money:
    """Of a Batch. `missing`: see `BatchOut.more_needed_inr`."""

    estimated_ocr: Decimal
    missing: Decimal | None


async def _money(session: AsyncSession, batches: Sequence[BatchRow]) -> dict[str, _Money]:
    estimates = await estimates_inr(
        session, [batch.id for batch in batches],
        page_price_inr=OcrSettings.from_settings(get_settings()).page_price_inr)
    missing = await missing_inr(
        session, [batch.id for batch in batches if batch.status == BatchStatus.PAUSED])
    return {batch_id: _Money(estimate, missing.get(batch_id))
            for batch_id, estimate in estimates.items()}


def _fields(batch: BatchRow, totals: BatchTotals, money: _Money) -> dict[str, Any]:
    return {
        "id": batch.id, "name": batch.name, "owner_id": batch.owner_id,
        "status": batch.status.value, "pause_reason": batch.pause_reason,
        "spending_limit_inr": float(batch.spending_limit_inr),
        "spent_inr": float(totals.spent_inr),
        "estimated_ocr_inr": float(money.estimated_ocr),
        "more_needed_inr": float(money.missing) if money.missing is not None else None,
        "outcomes": OutcomesOut(**{outcome or "unfinished": count
                                   for outcome, count in totals.outcomes.items()}),
        "created_at": batch.created_at, "started_at": batch.started_at,
        "finished_at": batch.finished_at}


def _report(report: BatchReport, processing: ProcessingOut | None) -> BatchReportOut:
    return BatchReportOut.model_validate({
        "doc_id": report.doc_id, "filename": report.filename, "outcome": report.outcome,
        "minutes": round(report.minutes, 1) if report.minutes is not None else None,
        "cost_inr": float(report.cost_inr), "processing": processing,
        "failures": [BatchFailureOut(step=step, kind=kind) for step, kind in report.failures]})
