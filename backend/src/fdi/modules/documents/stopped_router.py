"""`/api/v1/processing`, for admins only: the steps that stopped, their Retry, and the state
of the outside services (E2 spec §5.2, §5.3). One Report's status and Retry are in
`router.py`."""

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Response

from fdi.core.config import get_settings
from fdi.infrastructure.db.engine import SessionDep
from fdi.modules.audit import audited
from fdi.modules.audit.domain.events import AuditInputError, decode_cursor
from fdi.modules.documents.dependencies import DispatcherDep, ReportStatusesDep, ResolverDep
from fdi.modules.documents.pipeline.failures import RetryRules
from fdi.modules.documents.services.processing_health import service_states
from fdi.modules.documents.services.stopped_steps import (
    Budget,
    Retried,
    choose_reports,
    cost_of,
    retry_reports,
    stopped_steps,
)
from fdi.modules.documents.stopped_schemas import (
    MOST_REPORTS,
    RetryCostOut,
    RetryStoppedIn,
    RetryStoppedOut,
    ServiceStatesOut,
    StoppedStepsOut,
)
from fdi.modules.identity import AdminUserDep
from fdi.modules.jobs import RETRIES, RateLimitsDep, admit_retry, refund, set_quota_headers
from fdi.observability.correlation import CorrelationIdDep

router = APIRouter(prefix="/processing", tags=["processing"])

KindQuery = Annotated[str | None, Query(min_length=1, max_length=32)]


@router.get("/stopped", response_model=StoppedStepsOut)
async def list_stopped_steps(
    session: SessionDep,
    _admin: AdminUserDep,
    kind: KindQuery = None,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=MOST_REPORTS)] = 50,
) -> StoppedStepsOut:
    """Every step that stopped and has neither succeeded nor been asked for again since, the
    last to stop first."""
    try:
        after = decode_cursor(cursor) if cursor else None
    except AuditInputError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    return await stopped_steps(
        session, kind=kind, limit=limit,
        after=(after.occurred_at, after.event_id) if after is not None else None)


@router.get("/stopped/retry-cost", response_model=RetryCostOut)
async def stopped_retry_cost(
    session: SessionDep,
    _admin: AdminUserDep,
    statuses: ReportStatusesDep,
    kind: KindQuery = None,
    step_id: Annotated[list[str] | None, Query(min_length=1, max_length=MOST_REPORTS)] = None,
) -> RetryCostOut:
    """What the Retry of these would cost, to be shown before it is asked for. Send either
    `step_id`, once for each, or `kind`. To retry no Report but those counted here, send its
    `step_ids` then, also for a `kind`: another may have stopped meanwhile."""
    if (step_id is None) == (kind is None):
        raise HTTPException(status_code=422, detail="send either step_id or kind")
    chosen = await choose_reports(session, step_ids=step_id, kind=kind)
    return await cost_of(session, statuses, chosen)


@router.post("/stopped/retry", response_model=RetryStoppedOut)
@audited("report.processing_retried")
async def retry_stopped_steps(
    body: RetryStoppedIn,
    session: SessionDep,
    admin_id: AdminUserDep,
    resolver: ResolverDep,
    dispatcher: DispatcherDep,
    statuses: ReportStatusesDep,
    limits: RateLimitsDep,
    response: Response,
    correlation_id: CorrelationIdDep,
) -> RetryStoppedOut:
    """Retry the Reports of these steps, or of every step that stopped in this way, 100 at
    most. Each is retried as a whole and by itself, and the answer says what came of it.

    Send the cost that `retry-cost` showed. No more than that is started: a Report that no
    longer fits in it is `cost_not_accepted`. It counts as one of the admin's Retries of the
    day, and as none if nothing was asked for."""
    chosen = await choose_reports(session, step_ids=body.step_ids, kind=body.kind)
    await session.rollback()  # each Report has a transaction of its own
    quota = await admit_retry(limits, admin_id)
    done = Retried()
    try:
        await retry_reports(
            session, resolver, statuses, done, chosen=chosen,
            budget=Budget(body.accepted_cost_inr, body.accepted_unknown_cost),
            user_id=admin_id, correlation_id=correlation_id, kind=body.kind)
    finally:  # also if it broke off after some were started
        if done.asked:
            await dispatcher.flush()
        else:
            await refund(limits, RETRIES, admin_id, window_start=quota.window_start)
    if done.asked:
        set_quota_headers(response, quota)
    return RetryStoppedOut(reports=done.reports, beyond_limit=chosen.beyond_limit)


@router.get("/services", response_model=ServiceStatesOut)
async def list_service_states(
    session: SessionDep, _admin: AdminUserDep
) -> ServiceStatesOut:
    return await service_states(session, RetryRules.from_settings(get_settings()).breakers)
