"""Audit events (UX7, #88, ADR-0018): the write port and the reads.

`record_audit` is the ONE way an Audit event is written. It adds the row to
the caller's session and never commits, flushes or opens a transaction of
its own -- so the event commits with the change it records, or rolls back
with it. A request that fails after recording leaves no audit row behind,
and a change that commits always has its row.

The table is append-only (a trigger refuses UPDATE, DELETE and TRUNCATE --
migration 0027); this module has no update or delete path either.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

from sqlalchemy import Select, and_, func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.modules.audit.domain.events import (
    ActorKind,
    AuditPath,
    Cursor,
    bound_details,
    clip,
    clip_summary,
    like_contains,
    like_prefix,
    validate_action,
    validate_subject_type,
)
from fdi.modules.audit.models import AuditEventRow
from fdi.modules.identity.models import AppUser
from fdi.platform.obs.logging import get_correlation_id

# Deterministic ids for backfilled rows: uuid5(namespace, "table:id").
BACKFILL_NAMESPACE: Final = uuid.UUID("6f1c2a0e-9a51-4c43-8d1e-0d6c3f0a8b27")


def record_audit(
    session: AsyncSession,
    *,
    action: str,
    path: AuditPath | str,
    subject_type: str,
    subject_id: str,
    user_id: str | None,
    actor_kind: ActorKind | str,
    summary: str,
    company_id: str | None = None,
    workspace_id: str | None = None,
    details: Mapping[str, object] | None = None,
    request_id: str | None = None,
) -> AuditEventRow:
    """Add one Audit event to `session`'s transaction (never commits).

    `request_id` defaults to the correlation id bound for the current
    request or job, if any. `details` is bounded (`fdi.modules.audit.domain.events`); the
    summary is one readable sentence, clipped."""
    row = AuditEventRow(
        id=str(uuid.uuid4()),
        user_id=user_id,
        actor_kind=ActorKind(actor_kind).value,
        workspace_id=workspace_id,
        action=validate_action(action),
        path=AuditPath(path).value,
        subject_type=validate_subject_type(subject_type),
        subject_id=clip(str(subject_id), 64),
        company_id=company_id,
        summary=clip_summary(summary),
        details=bound_details(details),
        request_id=request_id if request_id is not None else (get_correlation_id() or None),
    )
    session.add(row)
    return row


@dataclass(frozen=True)
class AuditFilter:
    """What the Audit log asks for. Every member narrows; None ignores it."""

    user_id: str | None = None
    action_prefix: str | None = None
    path: str | None = None
    company_id: str | None = None
    subject_type: str | None = None
    subject_id: str | None = None
    occurred_from: datetime | None = None
    occurred_to: datetime | None = None
    # Free text: case-insensitive "contains" over the summary and the action.
    text: str | None = None
    # Events about one Agent run: the run as their subject, or named in
    # `details.agent_run_id` (the question that started it, its Approvals).
    agent_run_id: str | None = None


@dataclass(frozen=True)
class BackfillRow:
    """One Audit event copied from an older change table."""

    source_table: str
    source_id: str
    occurred_at: datetime
    user_id: str | None
    actor_kind: str
    action: str
    path: str
    subject_type: str
    subject_id: str
    company_id: str | None
    summary: str
    details: dict[str, object]


class AuditEventRepository:
    """Reads, and the backfill's idempotent insert. The caller owns the
    transaction."""

    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    @staticmethod
    def _filtered(stmt: Select[Any], f: AuditFilter) -> Select[Any]:
        e = AuditEventRow
        if f.user_id is not None:
            stmt = stmt.where(e.user_id == f.user_id)
        if f.action_prefix:
            stmt = stmt.where(e.action.like(like_prefix(f.action_prefix), escape="\\"))
        if f.path is not None:
            stmt = stmt.where(e.path == f.path)
        if f.company_id is not None:
            stmt = stmt.where(e.company_id == f.company_id)
        if f.subject_type is not None:
            stmt = stmt.where(e.subject_type == f.subject_type)
        if f.subject_id is not None:
            stmt = stmt.where(e.subject_id == f.subject_id)
        if f.occurred_from is not None:
            stmt = stmt.where(e.occurred_at >= f.occurred_from)
        if f.occurred_to is not None:
            stmt = stmt.where(e.occurred_at < f.occurred_to)
        if f.text:
            pattern = like_contains(f.text)
            stmt = stmt.where(or_(e.summary.ilike(pattern, escape="\\"),
                                  e.action.ilike(pattern, escape="\\")))
        if f.agent_run_id is not None:
            stmt = stmt.where(or_(
                and_(e.subject_type == "agent_run", e.subject_id == f.agent_run_id),
                e.details.op("->>")("agent_run_id") == f.agent_run_id,
            ))
        return stmt

    async def page(
        self, f: AuditFilter, *, after: Cursor | None, limit: int
    ) -> list[tuple[AuditEventRow, str | None]]:
        """Up to `limit` events matching `f`, newest first, strictly after
        `after`; each with its actor's email (None for system events)."""
        e = AuditEventRow
        stmt = self._filtered(
            select(e, AppUser.email).outerjoin(AppUser, AppUser.id == e.user_id), f
        )
        if after is not None:
            stmt = stmt.where(or_(
                e.occurred_at < after.occurred_at,
                and_(e.occurred_at == after.occurred_at, e.id < after.event_id),
            ))
        stmt = stmt.order_by(e.occurred_at.desc(), e.id.desc()).limit(limit)
        return [(row, email) for row, email in (await self._s.execute(stmt)).all()]

    async def get(self, event_id: str) -> tuple[AuditEventRow, str | None] | None:
        stmt = (
            select(AuditEventRow, AppUser.email)
            .outerjoin(AppUser, AppUser.id == AuditEventRow.user_id)
            .where(AuditEventRow.id == event_id)
        )
        found = (await self._s.execute(stmt)).first()
        return None if found is None else (found[0], found[1])

    async def for_subject(self, subject_type: str, subject_id: str) -> list[AuditEventRow]:
        stmt = (
            select(AuditEventRow)
            .where(AuditEventRow.subject_type == subject_type,
                   AuditEventRow.subject_id == subject_id)
            .order_by(AuditEventRow.occurred_at, AuditEventRow.id)
        )
        return list((await self._s.execute(stmt)).scalars().all())

    async def is_admin(self, user_id: str) -> bool:
        value = (
            await self._s.execute(select(AppUser.is_admin).where(AppUser.id == user_id))
        ).scalar_one_or_none()
        return bool(value)

    # -- backfill ----------------------------------------------------------

    async def first_live_event_at(self) -> datetime | None:
        """When the first Audit event written live (not backfilled) occurred:
        the backfill copies only history from before it, so a change both
        recorded live and kept in its own table is never counted twice."""
        stmt = select(func.min(AuditEventRow.occurred_at)).where(
            AuditEventRow.source_table.is_(None)
        )
        value: datetime | None = (await self._s.execute(stmt)).scalar_one_or_none()
        return value

    async def insert_backfilled(self, rows: Sequence[BackfillRow]) -> int:
        """Insert `rows`, skipping any whose (source_table, source_id) is
        already there. Returns how many were inserted."""
        if not rows:
            return 0
        values = [
            {
                "id": str(uuid.uuid5(BACKFILL_NAMESPACE, f"{r.source_table}:{r.source_id}")),
                "occurred_at": r.occurred_at,
                "user_id": r.user_id,
                "actor_kind": ActorKind(r.actor_kind).value,
                "workspace_id": None,
                "action": validate_action(r.action),
                "path": AuditPath(r.path).value,
                "subject_type": validate_subject_type(r.subject_type),
                "subject_id": clip(r.subject_id, 64),
                "company_id": r.company_id,
                "summary": clip_summary(r.summary),
                "details": bound_details(r.details),
                "request_id": None,
                "source_table": r.source_table,
                "source_id": r.source_id,
            }
            for r in rows
        ]
        stmt = (
            pg_insert(AuditEventRow)
            .values(values)
            .on_conflict_do_nothing()
            .returning(AuditEventRow.id)
        )
        return len((await self._s.execute(stmt)).all())
