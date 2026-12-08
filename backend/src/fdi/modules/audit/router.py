"""`/api/v1/audit-events`: the Audit log (UX7, #88, ADR-0018).

    GET /audit-events                  newest first; filters (incl. `q` free text and
                                       `agent_run_id`); cursor pagination
    GET /audit-events/export           the same filters, ?format=csv|json
    GET /audit-events/{id}             one event, its subject as it is now and,
                                       for an Agent run, the run's summary

Access: an Invitee sees their own events; an admin (`fdi-admin
grant-admin`) sees everyone's. Someone else's event is the same 404 as a
missing one. Read-only: nothing here, or anywhere, updates or deletes an
event.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel

from fdi.infrastructure.db.engine import SessionDep
from fdi.modules.audit.domain.events import (
    ActorKind,
    AuditInputError,
    AuditPath,
    decode_cursor,
    encode_cursor,
)
from fdi.modules.audit.domain.events import to_csv as audit_csv
from fdi.modules.audit.repositories.events import AuditFilter
from fdi.modules.audit.repositories.log import MAX_PAGE, AuditLog, AuditNotFound, EventView
from fdi.modules.identity import CurrentUserDep

router = APIRouter(prefix="/audit-events", tags=["audit"])

_Id = Annotated[str, Query(min_length=1, max_length=64)]


class AuditEventOut(BaseModel):
    id: str
    occurred_at: datetime
    user_id: str | None
    user_email: str | None
    actor_kind: ActorKind
    action: str
    path: AuditPath
    subject_type: str
    subject_id: str
    company_id: str | None
    workspace_id: str | None
    summary: str
    details: dict[str, object]
    request_id: str | None
    # Set only on events copied from an older change table by the backfill.
    source_table: str | None


class AuditEventListOut(BaseModel):
    events: list[AuditEventOut]
    # Pass as `cursor` for the next (older) page; None on the last page.
    next_cursor: str | None
    # True when the viewer is an admin and sees every Invitee's events.
    all_users: bool


class AuditSubjectOut(BaseModel):
    type: str
    id: str
    # False once the subject is gone; its events still stand.
    exists: bool
    label: str | None
    # The rest of what is known about the subject now (status, company...).
    attributes: dict[str, object]


class AuditEventDetailOut(AuditEventOut):
    subject: AuditSubjectOut
    # The linked Agent run's summary (never its tool calls -- those are at
    # `events_path`), when the event is about one.
    agent_run: dict[str, object] | None


def _out(e: EventView) -> AuditEventOut:
    r = e.row
    return AuditEventOut(
        id=r.id, occurred_at=r.occurred_at, user_id=r.user_id, user_email=e.user_email,
        actor_kind=ActorKind(r.actor_kind), action=r.action, path=AuditPath(r.path),
        subject_type=r.subject_type, subject_id=r.subject_id, company_id=r.company_id,
        workspace_id=r.workspace_id, summary=r.summary, details=dict(r.details or {}),
        request_id=r.request_id, source_table=r.source_table,
    )


def _filter(
    user_id: str | None, action: str | None, path: AuditPath | None, company_id: str | None,
    subject_type: str | None, subject_id: str | None, occurred_from: datetime | None,
    occurred_to: datetime | None, text: str | None = None, agent_run_id: str | None = None,
) -> AuditFilter:
    for label, value in (("from", occurred_from), ("to", occurred_to)):
        if value is not None and value.tzinfo is None:
            raise HTTPException(status_code=422,
                                detail=f"`{label}` needs a timezone, e.g. 2026-11-01T00:00:00Z")
    return AuditFilter(
        user_id=user_id, action_prefix=action, path=path.value if path else None,
        company_id=company_id, subject_type=subject_type, subject_id=subject_id,
        occurred_from=occurred_from, occurred_to=occurred_to,
        text=(text or "").strip() or None, agent_run_id=agent_run_id,
    )


class _Filters:
    """The shared query parameters of the list and the export."""

    def __init__(
        self,
        user_id: _Id | None = None,
        action: Annotated[str | None, Query(
            max_length=64, description="An action or its prefix: `company` matches "
                                       "`company.created`, `company.updated`, ...")] = None,
        path: AuditPath | None = None,
        company_id: _Id | None = None,
        subject_type: Annotated[str | None, Query(max_length=40)] = None,
        subject_id: _Id | None = None,
        occurred_from: Annotated[datetime | None, Query(
            alias="from", description="Inclusive, with a timezone.")] = None,
        occurred_to: Annotated[datetime | None, Query(
            alias="to", description="Exclusive, with a timezone.")] = None,
        q: Annotated[str | None, Query(
            max_length=200, description="Free text: a case-insensitive match anywhere in "
                                        "the summary or the action.")] = None,
        agent_run_id: Annotated[str | None, Query(
            min_length=1, max_length=64,
            description="Events about one Agent run: the run as the subject, or the run "
                        "named in the event's details (the question that started it, "
                        "its Approvals).")] = None,
    ) -> None:
        self.value = _filter(user_id, action, path, company_id, subject_type, subject_id,
                             occurred_from, occurred_to, q, agent_run_id)


FiltersDep = Annotated[_Filters, Depends()]


@router.get("", response_model=AuditEventListOut)
async def list_audit_events(
    session: SessionDep, viewer_id: CurrentUserDep, filters: FiltersDep,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE)] = 50,
) -> AuditEventListOut:
    """Newest first. A non-admin only ever gets their own events; asking for
    another Invitee's (`user_id`) returns none."""
    try:
        after = decode_cursor(cursor) if cursor else None
    except AuditInputError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    log = AuditLog(session, viewer_id)
    page = await log.page(filters.value, after=after, limit=limit)
    return AuditEventListOut(
        events=[_out(e) for e in page.events],
        next_cursor=encode_cursor(page.next_cursor) if page.next_cursor else None,
        all_users=await log.is_admin(),
    )


@router.get("/export", response_model=None,
            responses={200: {"model": AuditEventListOut,
                             "description": "The events, or with `format=csv` a CSV file."}})
async def export_audit_events(
    session: SessionDep, viewer_id: CurrentUserDep, filters: FiltersDep, response: Response,
    fmt: Annotated[Literal["csv", "json"], Query(alias="format")] = "csv",
) -> AuditEventListOut | Response:
    """Every event the list would page through, newest first (at most
    50,000; `X-Audit-Truncated: true` when there were more)."""
    log = AuditLog(session, viewer_id)
    export = await log.export(filters.value)
    headers = {"X-Audit-Truncated": "true" if export.truncated else "false"}
    events = [_out(e) for e in export.events]
    if fmt == "csv":
        return Response(
            content=audit_csv(e.model_dump() for e in events), media_type="text/csv",
            headers=headers | {
                "Content-Disposition": 'attachment; filename="audit-events.csv"'},
        )
    response.headers.update(headers)
    return AuditEventListOut(events=events, next_cursor=None, all_users=await log.is_admin())


@router.get("/{event_id}", response_model=AuditEventDetailOut)
async def get_audit_event(
    event_id: str, session: SessionDep, viewer_id: CurrentUserDep
) -> AuditEventDetailOut:
    try:
        detail = await AuditLog(session, viewer_id).event(event_id)
    except AuditNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    subject = dict(detail.subject)
    label = subject.pop("label", None)
    return AuditEventDetailOut(
        **_out(detail.event).model_dump(),
        subject=AuditSubjectOut(
            type=str(subject.pop("type")), id=str(subject.pop("id")),
            exists=bool(subject.pop("exists")),
            label=str(label) if label is not None else None, attributes=subject,
        ),
        agent_run=detail.agent_run,
    )
