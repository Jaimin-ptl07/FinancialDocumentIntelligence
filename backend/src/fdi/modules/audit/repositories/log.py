"""The Audit log (UX7, #88, ADR-0018): who may see which Audit events, what
an event's subject is now, and the one-off backfill from the older change
tables.

Access rule: an Invitee sees the Audit events they are the actor of (their
`user_id`); an admin (`app_user.is_admin`) sees every event, system events
included. Anything else is the same 404 as a missing event.

Agent internals are linked, not copied: an event about an Agent run carries
the run's id, and `AuditLog.event` adds the run's summary (status, counts,
its activity summary) read from `agent_run` on demand. The run's own Run
events stay at `/api/v1/agent-runs/{id}/events`.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Final

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from fdi.modules.agents.models import AgentApprovalRow, AgentRunRow, ConversationRow
from fdi.modules.audit.domain.events import ActorKind, AuditPath, Cursor, clip
from fdi.modules.audit.models import AuditEventRow
from fdi.modules.audit.repositories.events import (
    BACKFILL_NAMESPACE,
    AuditEventRepository,
    AuditFilter,
    BackfillRow,
)
from fdi.modules.companies.models import Company, CompanyChange, ReportLinkChange, Workspace
from fdi.modules.documents.models import Document
from fdi.modules.extraction.models import (
    ExtractionRun,
    ExtractionSchema,
    ExtractionSchemaVersion,
    FieldRead,
    ValueReview,
)
from fdi.modules.identity.models import AppUser
from fdi.modules.research.models import ResearchReportRow, ResearchSessionRow

MAX_PAGE: Final = 200
MAX_EXPORT: Final = 50_000


class AuditNotFound(LookupError):
    """No such event, or one the caller may not see."""


@dataclass(frozen=True)
class EventView:
    row: AuditEventRow
    user_email: str | None


@dataclass(frozen=True)
class EventDetail:
    event: EventView
    subject: dict[str, object]
    agent_run: dict[str, object] | None


@dataclass(frozen=True)
class Page:
    events: list[EventView]
    next_cursor: Cursor | None


@dataclass(frozen=True)
class Export:
    events: list[EventView]
    truncated: bool


async def company_of_report(session: AsyncSession, doc_id: str) -> str | None:
    """The Company a Report is filed under, for an event's company filter."""
    value: str | None = (
        await session.execute(select(Document.company_id).where(Document.id == doc_id))
    ).scalar_one_or_none()
    return value


async def fiscal_year_of_report(session: AsyncSession, doc_id: str) -> str | None:
    value: str | None = (
        await session.execute(select(Document.fiscal_year).where(Document.id == doc_id))
    ).scalar_one_or_none()
    return value


async def schema_name(session: AsyncSession, schema_id: str) -> str | None:
    value: str | None = (
        await session.execute(
            select(ExtractionSchema.name).where(ExtractionSchema.id == schema_id))
    ).scalar_one_or_none()
    return value


async def company_of_read(session: AsyncSession, read_id: str) -> str | None:
    """The Company of the Report an Extracted value was read from."""
    value: str | None = (
        await session.execute(
            select(Document.company_id)
            .join(FieldRead, FieldRead.doc_id == Document.id)
            .where(FieldRead.id == read_id)
        )
    ).scalar_one_or_none()
    return value


class AuditLog:
    """Audit events as one Invitee may see them."""

    def __init__(self, session: AsyncSession, viewer_id: str) -> None:
        self._s = session
        self._viewer = viewer_id
        self._repo = AuditEventRepository(session)
        self._admin: bool | None = None

    async def is_admin(self) -> bool:
        if self._admin is None:
            self._admin = await self._repo.is_admin(self._viewer)
        return self._admin

    async def _scoped(self, f: AuditFilter) -> AuditFilter | None:
        """`f` narrowed to what the viewer may see; None when it can match
        nothing (a non-admin asking for someone else's events)."""
        if await self.is_admin():
            return f
        if f.user_id is not None and f.user_id != self._viewer:
            return None
        return AuditFilter(**{**f.__dict__, "user_id": self._viewer})

    async def page(self, f: AuditFilter, *, after: Cursor | None, limit: int) -> Page:
        scoped = await self._scoped(f)
        if scoped is None:
            return Page(events=[], next_cursor=None)
        limit = max(1, min(limit, MAX_PAGE))
        rows = await self._repo.page(scoped, after=after, limit=limit + 1)
        events = [EventView(r, email) for r, email in rows[:limit]]
        last = events[-1].row if events and len(rows) > limit else None
        return Page(
            events=events,
            next_cursor=Cursor(last.occurred_at, last.id) if last is not None else None,
        )

    async def export(self, f: AuditFilter, *, limit: int = MAX_EXPORT) -> Export:
        """Every visible event matching `f`, newest first, up to `limit`."""
        scoped = await self._scoped(f)
        if scoped is None:
            return Export(events=[], truncated=False)
        out: list[EventView] = []
        after: Cursor | None = None
        while (want := min(1_000, limit - len(out))) > 0:
            batch = await self._repo.page(scoped, after=after, limit=want)
            out.extend(EventView(r, email) for r, email in batch)
            if len(batch) < want:
                return Export(events=out, truncated=False)
            after = Cursor(batch[-1][0].occurred_at, batch[-1][0].id)
        more = await self._repo.page(scoped, after=after, limit=1)
        return Export(events=out, truncated=bool(more))

    async def event(self, event_id: str) -> EventDetail:
        found = await self._repo.get(event_id)
        if found is None:
            raise AuditNotFound(f"audit event {event_id} not found")
        row, email = found
        if row.user_id != self._viewer and not await self.is_admin():
            raise AuditNotFound(f"audit event {event_id} not found")
        subject = await subject_summary(self._s, row.subject_type, row.subject_id)
        run_id = _linked_run_id(row)
        run = await agent_run_summary(self._s, run_id) if run_id is not None else None
        return EventDetail(event=EventView(row, email), subject=subject, agent_run=run)


def _linked_run_id(row: AuditEventRow) -> str | None:
    if row.subject_type == "agent_run":
        return row.subject_id
    value = (row.details or {}).get("agent_run_id")
    return value if isinstance(value, str) else None


async def agent_run_summary(session: AsyncSession, run_id: str) -> dict[str, object] | None:
    """What the Audit log shows of a linked Agent run -- never its tool
    calls; those are read from the run's events on demand."""
    run = await session.get(AgentRunRow, run_id)
    if run is None:
        return {"id": run_id, "exists": False}
    decided = await session.execute(
        select(AgentApprovalRow, AppUser.email)
        .outerjoin(AppUser, AppUser.id == AgentApprovalRow.decided_by)
        .where(AgentApprovalRow.run_id == run_id)
        .order_by(AgentApprovalRow.created_at, AgentApprovalRow.id)
    )
    # Who answered each Approval, and when: the run's own view
    # (`/agent-runs/{id}`) says what was asked, not who answered it.
    approvals = [
        {"approval_id": a.id, "action": a.action,
         "arguments_summary": clip(a.arguments_summary, 500), "status": a.status,
         "decided_by_email": email,
         "decided_at": a.decided_at.isoformat() if a.decided_at else None,
         "note": clip(a.note, 1000) if a.note else None}
        for a, email in decided.all()
    ]
    return {
        "id": run.id, "exists": True, "graph": run.graph, "status": run.status,
        "stop_reason": run.stop_reason, "request": clip(run.request, 500),
        "conversation_id": run.conversation_id,
        "research_session_id": run.research_session_id, "company_id": run.company_id,
        "steps": run.steps, "dispatches": run.dispatches, "tool_calls": run.tool_calls,
        "input_tokens": run.input_tokens, "output_tokens": run.output_tokens,
        "created_at": run.created_at.isoformat() if run.created_at else None,
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
        "activity_summary": run.activity_summary, "approvals": approvals,
        "events_path": f"/api/v1/agent-runs/{run.id}/events",
    }


async def subject_summary(
    session: AsyncSession, subject_type: str, subject_id: str
) -> dict[str, object]:
    """The event's subject as it is now: `exists` false once it is gone (a
    deleted Workspace, a removed Report) -- the event itself still stands."""
    base: dict[str, object] = {"type": subject_type, "id": subject_id}
    loader = _SUBJECTS.get(subject_type)
    found = await loader(session, subject_id) if loader is not None else None
    if found is None:
        return base | {"exists": False, "label": None}
    return base | {"exists": True} | found


async def _company(s: AsyncSession, i: str) -> dict[str, object] | None:
    c = await s.get(Company, i)
    return None if c is None else {"label": c.name, "cin": c.cin}


async def _report(s: AsyncSession, i: str) -> dict[str, object] | None:
    d = await s.get(Document, i)
    if d is None:
        return None
    return {"label": d.filename or d.doc_key, "company_id": d.company_id,
            "fiscal_year": d.fiscal_year, "version": d.version}


async def _workspace(s: AsyncSession, i: str) -> dict[str, object] | None:
    w = await s.get(Workspace, i)
    return None if w is None else {"label": w.name}


async def _conversation(s: AsyncSession, i: str) -> dict[str, object] | None:
    c = await s.get(ConversationRow, i)
    return None if c is None else {"label": c.title, "company_id": c.company_id}


async def _research_session(s: AsyncSession, i: str) -> dict[str, object] | None:
    r = await s.get(ResearchSessionRow, i)
    return None if r is None else {"label": r.title, "status": r.status,
                                   "company_id": r.company_id}


async def _research_report(s: AsyncSession, i: str) -> dict[str, object] | None:
    r = await s.get(ResearchReportRow, i)
    return None if r is None else {"label": r.title, "status": r.status, "kind": r.kind,
                                   "research_session_id": r.session_id}


async def _agent_run(s: AsyncSession, i: str) -> dict[str, object] | None:
    r = await s.get(AgentRunRow, i)
    return None if r is None else {"label": clip(r.request, 200), "status": r.status,
                                   "graph": r.graph}


async def _approval(s: AsyncSession, i: str) -> dict[str, object] | None:
    a = await s.get(AgentApprovalRow, i)
    return None if a is None else {"label": a.action, "status": a.status,
                                   "agent_run_id": a.run_id}


async def _schema(s: AsyncSession, i: str) -> dict[str, object] | None:
    sc = await s.get(ExtractionSchema, i)
    return None if sc is None else {"label": sc.name}


async def _extraction_run(s: AsyncSession, i: str) -> dict[str, object] | None:
    r = await s.get(ExtractionRun, i)
    if r is None:
        return None
    version = (await s.get(ExtractionSchemaVersion, r.schema_version_id)
               if r.schema_version_id else None)
    return {"label": f"Extraction run {r.id[:8]}", "status": r.status, "counts": r.counts,
            "schema_id": r.schema_id, "is_draft": r.is_draft,
            "schema_version": version.version if version else None}


async def _extracted_value(s: AsyncSession, i: str) -> dict[str, object] | None:
    r = await s.get(FieldRead, i)
    return None if r is None else {"label": f"Field {r.field_id[:8]}", "doc_id": r.doc_id,
                                   "field_id": r.field_id, "value": r.value}


_SUBJECTS: Final[dict[str, Callable[[AsyncSession, str], Awaitable[dict[str, object] | None]]]] = {
    "company": _company,
    "report": _report,
    "workspace": _workspace,
    "conversation": _conversation,
    "research_session": _research_session,
    "research_report": _research_report,
    "agent_run": _agent_run,
    "agent_approval": _approval,
    "extraction_schema": _schema,
    "extraction_run": _extraction_run,
    "extracted_value": _extracted_value,
}


# -- backfill ------------------------------------------------------------------

_COMPANY_ACTIONS: Final = {
    "create": ("company.created", "created Company"),
    "update": ("company.updated", "updated Company"),
    "add_identifier": ("company.identifier_added", "added an identifier to Company"),
    "remove_identifier": ("company.identifier_removed", "removed an identifier from Company"),
}
_REPORT_ACTIONS: Final = {
    "confirm": ("report.link_confirmed", "confirmed the Company of Report"),
    "correct_company": ("report.link_corrected", "corrected the Company of Report"),
    "correct_fiscal_year": ("report.fiscal_year_corrected",
                            "corrected the Fiscal year of Report"),
}


@dataclass
class BackfillCounts:
    """Rows copied (`inserted`) and rows seen (`seen`) per source table."""

    seen: dict[str, int] = field(default_factory=dict)
    inserted: dict[str, int] = field(default_factory=dict)


async def _company_changes(s: AsyncSession, before: datetime) -> list[BackfillRow]:
    rows = (await s.execute(
        select(CompanyChange, Company.name)
        .join(Company, Company.id == CompanyChange.company_id)
        .where(CompanyChange.at < before)
    )).all()
    out = []
    for c, name in rows:
        action, verb = _COMPANY_ACTIONS.get(c.action, (f"company.{c.action}", c.action))
        out.append(BackfillRow(
            source_table="company_change", source_id=c.id, occurred_at=c.at,
            user_id=c.invitee_id, actor_kind=ActorKind.USER, action=action,
            path=AuditPath.FILINGS, subject_type="company", subject_id=c.company_id,
            company_id=c.company_id, summary=f"{verb} {name}", details=dict(c.detail)))
    return out


async def _report_changes(s: AsyncSession, before: datetime) -> list[BackfillRow]:
    rows = (await s.execute(
        select(ReportLinkChange, Document.company_id, Document.filename)
        .join(Document, Document.id == ReportLinkChange.doc_id)
        .where(ReportLinkChange.at < before)
    )).all()
    out = []
    for c, company_id, filename in rows:
        action, verb = _REPORT_ACTIONS.get(c.action, (f"report.{c.action}", c.action))
        out.append(BackfillRow(
            source_table="report_link_change", source_id=c.id, occurred_at=c.at,
            user_id=c.invitee_id, actor_kind=ActorKind.USER, action=action,
            path=AuditPath.FILINGS, subject_type="report", subject_id=c.doc_id,
            company_id=company_id, summary=f"{verb} {filename or c.doc_id}",
            details=dict(c.detail)))
    return out


async def _value_reviews(s: AsyncSession, before: datetime) -> list[BackfillRow]:
    rows = (await s.execute(
        select(ValueReview, FieldRead.doc_id, Document.company_id)
        .join(FieldRead, FieldRead.id == ValueReview.read_id)
        .join(Document, Document.id == FieldRead.doc_id)
        .where(ValueReview.created_at < before)
    )).all()
    return [
        BackfillRow(
            source_table="value_review", source_id=v.id, occurred_at=v.created_at,
            user_id=v.user_id, actor_kind=ActorKind.USER, action="extracted_value.reviewed",
            path=AuditPath.EXTRACTION, subject_type="extracted_value", subject_id=v.read_id,
            company_id=company_id,
            summary=f"{v.action} an Extracted value",
            details={"review": v.action, "value": v.value, "note": v.note, "doc_id": doc_id})
        for v, doc_id, company_id in rows
    ]


async def _approvals(s: AsyncSession, before: datetime) -> list[BackfillRow]:
    rows = (await s.execute(
        select(AgentApprovalRow, AgentRunRow.company_id)
        .join(AgentRunRow, AgentRunRow.id == AgentApprovalRow.run_id)
        .where(AgentApprovalRow.decided_at.is_not(None),
               AgentApprovalRow.decided_at < before,
               AgentApprovalRow.status.in_(("approved", "rejected")))
    )).all()
    out = []
    for a, company_id in rows:
        assert a.decided_at is not None
        out.append(BackfillRow(
            source_table="agent_approval", source_id=a.id, occurred_at=a.decided_at,
            user_id=a.decided_by, actor_kind=ActorKind.USER, action="approval.decided",
            path=AuditPath.RESEARCH, subject_type="agent_approval", subject_id=a.id,
            company_id=company_id,
            summary=f"{a.status} the agent's request to {a.action}",
            details={"agent_run_id": a.run_id, "decision": a.status, "action": a.action}
            | ({"note": a.note} if a.note else {})))
    return out


async def _extraction_runs(s: AsyncSession, before: datetime) -> list[BackfillRow]:
    rows = (await s.execute(
        select(ExtractionRun, ExtractionRun.schema_id,
               ExtractionSchemaVersion.version, ExtractionSchema.name)
        .outerjoin(ExtractionSchemaVersion,
                   ExtractionSchemaVersion.id == ExtractionRun.schema_version_id)
        .join(ExtractionSchema, ExtractionSchema.id == ExtractionRun.schema_id)
        .where(ExtractionRun.created_at < before)
    )).all()
    return [
        BackfillRow(
            source_table="extraction_run", source_id=r.id, occurred_at=r.created_at,
            user_id=r.user_id, actor_kind=ActorKind.USER,
            action="extraction_run.retried" if r.retry_of else "extraction_run.started",
            path=AuditPath.EXTRACTION, subject_type="extraction_run", subject_id=r.id,
            company_id=None,
            summary=(f"{'retried' if r.retry_of else 'started'} an Extraction run of "
                     + (f"the draft of {name} (dry run)" if r.is_draft else f"{name} v{version}")),
            details={"schema_id": schema_id, "version": version, "use_draft": r.is_draft,
                     "retry_of": r.retry_of})
        for r, schema_id, version, name in rows
    ]


async def _agent_runs(s: AsyncSession, before: datetime) -> list[BackfillRow]:
    rows = (await s.execute(
        select(AgentRunRow).where(AgentRunRow.created_at < before)
    )).scalars().all()
    return [
        BackfillRow(
            source_table="agent_run", source_id=r.id, occurred_at=r.created_at,
            user_id=r.user_id, actor_kind=ActorKind.USER, action="agent_run.started",
            path=AuditPath.RESEARCH, subject_type="agent_run", subject_id=r.id,
            company_id=r.company_id, summary=f"asked: {clip(r.request, 200)}",
            details={"agent_run_id": r.id, "graph": r.graph,
                     "conversation_id": r.conversation_id,
                     "research_session_id": r.research_session_id})
        for r in rows
    ]


async def _conversations(s: AsyncSession, before: datetime) -> list[BackfillRow]:
    rows = (await s.execute(
        select(ConversationRow).where(ConversationRow.created_at < before)
    )).scalars().all()
    return [
        BackfillRow(
            source_table="conversation", source_id=c.id, occurred_at=c.created_at,
            user_id=c.user_id, actor_kind=ActorKind.USER, action="conversation.created",
            path=AuditPath.RESEARCH, subject_type="conversation", subject_id=c.id,
            company_id=c.company_id, summary=f"started the Conversation {c.title}",
            details={"title": c.title})
        for c in rows
    ]


async def _research_sessions(s: AsyncSession, before: datetime) -> list[BackfillRow]:
    rows = (await s.execute(
        select(ResearchSessionRow).where(ResearchSessionRow.created_at < before)
    )).scalars().all()
    return [
        BackfillRow(
            source_table="research_session", source_id=r.id, occurred_at=r.created_at,
            user_id=r.user_id, actor_kind=ActorKind.USER, action="research_session.created",
            path=AuditPath.RESEARCH, subject_type="research_session", subject_id=r.id,
            company_id=r.company_id, summary=f"saved the Research session {r.title}",
            details={"title": r.title, "conversation_id": r.conversation_id})
        for r in rows
    ]


BACKFILL_SOURCES: Final[Sequence[
    tuple[str, Callable[[AsyncSession, datetime], Awaitable[list[BackfillRow]]]]
]] = (
    ("company_change", _company_changes),
    ("report_link_change", _report_changes),
    ("value_review", _value_reviews),
    ("agent_approval", _approvals),
    ("extraction_run", _extraction_runs),
    ("agent_run", _agent_runs),
    ("conversation", _conversations),
    ("research_session", _research_sessions),
)

_BATCH: Final = 500


async def backfill_audit_events(
    session_factory: async_sessionmaker[AsyncSession], *, before: datetime | None = None
) -> tuple[BackfillCounts, datetime]:
    """Copy history from the older change tables into `audit_event`, once.

    Only rows from before `before` are copied -- by default the first event
    recorded live, so history recorded both ways is never counted twice;
    with no live event yet, the database's current time. Each copied row is
    keyed by (source table, source id) with a deterministic id, so re-running
    inserts nothing new. One transaction per source table."""
    counts = BackfillCounts()
    async with session_factory() as s:
        if before is None:
            before = await AuditEventRepository(s).first_live_event_at()
        if before is None:
            now: datetime = (await s.execute(select(func.clock_timestamp()))).scalar_one()
            before = now
    for table, load in BACKFILL_SOURCES:
        async with session_factory() as s:
            rows = await load(s, before)
            repo = AuditEventRepository(s)
            inserted = 0
            for i in range(0, len(rows), _BATCH):
                inserted += await repo.insert_backfilled(rows[i:i + _BATCH])
            await s.commit()
        counts.seen[table] = len(rows)
        counts.inserted[table] = inserted
    return counts, before


def backfill_id(source_table: str, source_id: str) -> str:
    """The id the backfill gives the copy of one source row."""
    return str(uuid.uuid5(BACKFILL_NAMESPACE, f"{source_table}:{source_id}"))
