"""Persistence for Conversations and their messages (S7, migration 0022).

Ownership is part of every read: a Conversation another Invitee owns is
indistinguishable from one that does not exist. Messages are ordered by a
gap-free per-Conversation sequence, allocated on the Conversation row (whose
row lock serialises concurrent posts), exactly like S6's Run events.
"""

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from sqlalchemy import and_, delete, exists, func, literal, or_, select, update
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.types import String

from fdi.modules.agents.domain.conversations import PageCursor, like_contains
from fdi.modules.agents.models import AgentRunRow, ConversationMessageRow, ConversationRow


@dataclass(frozen=True)
class ConversationPage:
    conversations: list[ConversationRow]
    # The last row of a full page: pass it back for the next one.
    next_cursor: PageCursor | None


class ConversationRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def create(self, *, user_id: str, title: str, company_id: str | None = None,
                     conversation_id: str | None = None,
                     company_ids: Sequence[str] | None = None,
                     title_source: str = "user") -> ConversationRow:
        ids = list(company_ids) if company_ids else ([company_id] if company_id else [])
        row = ConversationRow(id=conversation_id or str(uuid.uuid4()), user_id=user_id,
                              title=title, company_id=ids[0] if ids else None,
                              company_ids=ids, title_source=title_source, last_seq=0)
        self._s.add(row)
        await self._s.flush()
        return row

    async def get_for_user(self, conversation_id: str, user_id: str) -> ConversationRow | None:
        row: ConversationRow | None = await self._s.scalar(
            select(ConversationRow).where(ConversationRow.id == conversation_id,
                                          ConversationRow.user_id == user_id)
            .execution_options(populate_existing=True)
        )
        return row

    async def get(self, conversation_id: str) -> ConversationRow | None:
        row: ConversationRow | None = await self._s.get(
            ConversationRow, conversation_id, populate_existing=True)
        return row

    async def list_for_user(self, user_id: str, *, limit: int = 50) -> list[ConversationRow]:
        rows = await self._s.scalars(
            select(ConversationRow).where(ConversationRow.user_id == user_id)
            .order_by(ConversationRow.updated_at.desc(), ConversationRow.id).limit(limit)
        )
        return list(rows)

    async def search_for_user(
        self, user_id: str, *, limit: int = 50, query: str | None = None,
        company_id: str | None = None, after: PageCursor | None = None,
    ) -> ConversationPage:
        """The Invitee's Conversations, most recently active first. `query`
        matches the title or any message's text (case-insensitive contains);
        `company_id` keeps those whose scope includes that Company."""
        stmt = select(ConversationRow).where(ConversationRow.user_id == user_id)
        if query:
            pattern = like_contains(query)
            stmt = stmt.where(or_(
                ConversationRow.title.ilike(pattern, escape="\\"),
                exists().where(ConversationMessageRow.conversation_id == ConversationRow.id,
                               ConversationMessageRow.text.ilike(pattern, escape="\\")),
            ))
        if company_id:
            stmt = stmt.where(ConversationRow.company_ids.contains(
                literal([company_id], ARRAY(String(36)))))
        if after is not None:
            stmt = stmt.where(or_(
                ConversationRow.updated_at < after.updated_at,
                and_(ConversationRow.updated_at == after.updated_at,
                     ConversationRow.id > after.conversation_id)))
        rows = list(await self._s.scalars(
            stmt.order_by(ConversationRow.updated_at.desc(), ConversationRow.id)
            .limit(limit + 1)))
        more = len(rows) > limit
        rows = rows[:limit]
        last = rows[-1] if more and rows else None
        return ConversationPage(rows, PageCursor(last.updated_at, last.id) if last else None)

    async def rename(self, conversation_id: str, user_id: str, title: str,
                     *, source: str = "user") -> bool:
        res = await self._s.execute(
            update(ConversationRow)
            .where(ConversationRow.id == conversation_id, ConversationRow.user_id == user_id)
            .values(title=title, title_source=source)
        )
        return bool(res.rowcount == 1)  # type: ignore[attr-defined]

    async def set_scope(self, conversation_id: str, user_id: str,
                        company_ids: Sequence[str]) -> bool:
        ids = list(company_ids)
        res = await self._s.execute(
            update(ConversationRow)
            .where(ConversationRow.id == conversation_id, ConversationRow.user_id == user_id)
            .values(company_ids=ids, company_id=ids[0] if ids else None)
        )
        return bool(res.rowcount == 1)  # type: ignore[attr-defined]

    async def title_from_question(self, conversation_id: str, title: str) -> bool:
        """Replace a still-default title (never one the Invitee chose)."""
        res = await self._s.execute(
            update(ConversationRow)
            .where(ConversationRow.id == conversation_id,
                   ConversationRow.title_source == "default")
            .values(title=title, title_source="auto")
        )
        return bool(res.rowcount == 1)  # type: ignore[attr-defined]

    async def delete(self, conversation_id: str, user_id: str) -> bool:
        res = await self._s.execute(
            delete(ConversationRow)
            .where(ConversationRow.id == conversation_id, ConversationRow.user_id == user_id)
        )
        return bool(res.rowcount == 1)  # type: ignore[attr-defined]

    async def add_message(
        self, conversation_id: str, *, role: str, kind: str, text: str,
        run_id: str | None = None, claims: Sequence[Mapping[str, object]] | None = None,
        not_verified: Sequence[Mapping[str, object]] | None = None,
        citations: Sequence[Mapping[str, object]] | None = None,
        scope: Mapping[str, object] | None = None,
    ) -> ConversationMessageRow:
        seq = (await self._s.execute(
            update(ConversationRow).where(ConversationRow.id == conversation_id)
            .values(last_seq=ConversationRow.last_seq + 1, updated_at=func.now())
            .returning(ConversationRow.last_seq)
        )).scalar_one()
        row = ConversationMessageRow(
            id=str(uuid.uuid4()), conversation_id=conversation_id, seq=int(seq), role=role,
            kind=kind, text=text, run_id=run_id,
            claims=[dict(c) for c in claims] if claims is not None else None,
            not_verified=[dict(c) for c in not_verified] if not_verified is not None else None,
            citations=[dict(c) for c in citations] if citations is not None else None,
            scope=dict(scope) if scope is not None else None,
        )
        self._s.add(row)
        await self._s.flush()
        return row

    async def messages(self, conversation_id: str, *, after_seq: int = 0,
                       limit: int = 200) -> list[ConversationMessageRow]:
        rows = await self._s.scalars(
            select(ConversationMessageRow)
            .where(ConversationMessageRow.conversation_id == conversation_id,
                   ConversationMessageRow.seq > after_seq)
            .order_by(ConversationMessageRow.seq).limit(limit)
        )
        return list(rows)

    async def recent_messages(self, conversation_id: str, *, before_run: str | None,
                              limit: int) -> list[ConversationMessageRow]:
        """The last `limit` messages, oldest first, excluding the question
        that started `before_run` (the run being executed asks it itself)."""
        stmt = select(ConversationMessageRow).where(
            ConversationMessageRow.conversation_id == conversation_id)
        if before_run is not None:
            stmt = stmt.where((ConversationMessageRow.run_id.is_(None))
                              | (ConversationMessageRow.run_id != before_run))
        rows = list(await self._s.scalars(
            stmt.order_by(ConversationMessageRow.seq.desc()).limit(limit)))
        return list(reversed(rows))

    async def answer_for_run(self, run_id: str) -> ConversationMessageRow | None:
        row: ConversationMessageRow | None = await self._s.scalar(
            select(ConversationMessageRow).where(ConversationMessageRow.run_id == run_id,
                                                 ConversationMessageRow.role == "assistant")
        )
        return row

    async def runs(self, conversation_id: str) -> list[AgentRunRow]:
        rows = await self._s.scalars(
            select(AgentRunRow).where(AgentRunRow.conversation_id == conversation_id)
            .order_by(AgentRunRow.created_at, AgentRunRow.id)
        )
        return list(rows)
