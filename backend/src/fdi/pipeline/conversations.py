"""Conversations (S7, design §8.4, ADR-0011): an Invitee's thread of
questions, each answered by an Agent run of the supervisor graph.

Posting a message writes the question, creates its Agent run (S6) with the
Conversation's Company scope (UX3: one or more Companies, `company_ids` in the
run's params) and any explicit context, and owes the run's outbox row -- all
in the caller's transaction. A Conversation still titled by default takes its
first question as its title (UX3, `fdi.modules.agents.domain.conversations.auto_title`).
When the run finishes, the
runtime writes the answer back as an assistant message (with its verified and
not-verified Claims and citations); a follow-up run in the same Conversation
starts from the last messages and every Claim earlier runs VERIFIED.

A Conversation belongs to its Invitee: every operation takes the caller's id,
and someone else's Conversation is the same "not found" as none at all.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from fdi.modules.agents.domain.conversations import (
    DEFAULT_TITLE,
    ChatInputError,
    PageCursor,
    auto_title,
    normalise_company_ids,
)
from fdi.modules.agents.domain.runtime import TERMINAL_RUN_STATUSES, Budget
from fdi.modules.agents.repositories.conversations import ConversationPage, ConversationRepository
from fdi.modules.agents.runtime.runs import AgentRunService, GraphSpec, RunNotFound, RunRejected
from fdi.modules.companies.models import Company
from fdi.modules.usage import SpendCap
from fdi.platform.db.models import ConversationMessageRow, ConversationRow
from fdi.platform.db.research_repository import ResearchRepository

MAX_TITLE = 200
MAX_MESSAGE = 4_000


class ConversationNotFound(RunNotFound):
    pass


@dataclass(frozen=True)
class Posted:
    conversation_id: str
    message_id: str
    run_id: str
    outbox_id: str
    # The title the first question gave a default-titled Conversation.
    retitled: str | None = None


def _title(text: str) -> str:
    cleaned = " ".join(text.split())
    if not cleaned:
        raise RunRejected("a Conversation needs a title")
    return cleaned[:MAX_TITLE]


class ConversationService:
    """Stateless over the caller's session: the caller commits."""

    def __init__(self, session: AsyncSession) -> None:
        self._s = session
        self._repo = ConversationRepository(session)

    async def _scope(self, company_ids: Sequence[str | None]) -> list[str]:
        try:
            ids = normalise_company_ids(company_ids)
        except ChatInputError as exc:
            raise RunRejected(str(exc)) from exc
        for company_id in ids:
            if await self._s.get(Company, company_id) is None:
                raise RunRejected(f"no Company {company_id}")
        return ids

    async def create(self, user_id: str, *, title: str | None = None,
                     company_id: str | None = None,
                     company_ids: Sequence[str] | None = None) -> ConversationRow:
        ids = await self._scope(list(company_ids) if company_ids else [company_id])
        named = bool(title and title.strip())
        return await self._repo.create(user_id=user_id,
                                       title=_title(title if named and title else DEFAULT_TITLE),
                                       company_ids=ids,
                                       title_source="user" if named else "default")

    async def get(self, conversation_id: str, user_id: str) -> ConversationRow:
        row = await self._repo.get_for_user(conversation_id, user_id)
        if row is None:
            raise ConversationNotFound(f"conversation {conversation_id} not found")
        return row

    async def list_for(self, user_id: str, *, limit: int = 50) -> list[ConversationRow]:
        return await self._repo.list_for_user(user_id, limit=limit)

    async def search(self, user_id: str, *, limit: int = 50, query: str | None = None,
                     company_id: str | None = None,
                     after: PageCursor | None = None) -> ConversationPage:
        q = " ".join((query or "").split())
        return await self._repo.search_for_user(user_id, limit=limit, query=q or None,
                                                company_id=company_id, after=after)

    async def set_scope(self, conversation_id: str, user_id: str,
                        company_ids: Sequence[str]) -> ConversationRow:
        """Change which Companies the Conversation is about. Questions
        already asked keep the scope they ran with; the next one uses this."""
        await self.get(conversation_id, user_id)
        ids = await self._scope(company_ids)
        await self._repo.set_scope(conversation_id, user_id, ids)
        return await self.get(conversation_id, user_id)

    async def rename(self, conversation_id: str, user_id: str, title: str) -> ConversationRow:
        if not await self._repo.rename(conversation_id, user_id, _title(title)):
            raise ConversationNotFound(f"conversation {conversation_id} not found")
        return await self.get(conversation_id, user_id)

    async def delete(self, conversation_id: str, user_id: str) -> None:
        """Delete the Conversation and its messages. Runs still in flight are
        cancelled first (nothing is written for a thread that is gone); the
        runs themselves stay, unlinked, as the audit."""
        await self.get(conversation_id, user_id)
        for run in await self._repo.runs(conversation_id):
            if run.status not in TERMINAL_RUN_STATUSES:
                await AgentRunService.cancel(self._s, run.id, user_id)
        await self._repo.delete(conversation_id, user_id)

    async def post(
        self, conversation_id: str, user_id: str, *, text: str, spec: GraphSpec,
        base_budget: Budget, correlation_id: str,
        context: Mapping[str, object] | None = None, api_job_id: str | None = None,
        spend_cap: SpendCap | None = None,
    ) -> Posted:
        conversation = await self.get(conversation_id, user_id)
        question = text.strip()
        if not question:
            raise RunRejected("a message needs text")
        if len(question) > MAX_MESSAGE:
            raise RunRejected(f"a message is at most {MAX_MESSAGE} characters")
        params: dict[str, object] = {k: v for k, v in (context or {}).items()
                                     if k in ("fiscal_years", "basis") and v}
        scope_ids = list(conversation.company_ids or [])
        if not scope_ids and conversation.company_id:
            scope_ids = [conversation.company_id]
        if scope_ids:
            params["company_ids"] = scope_ids
        # S8: a Conversation saved as a Research session extends it -- the
        # run starts from the session's Findings and saves its own into it.
        research = await ResearchRepository(self._s).for_conversation(conversation.id)
        submitted = await AgentRunService.submit(
            self._s, spec, user_id=user_id, request=question, params=params,
            base_budget=base_budget, correlation_id=correlation_id,
            company_id=conversation.company_id, conversation_id=conversation.id,
            api_job_id=api_job_id, spend_cap=spend_cap,
            research_session_id=research.id if research is not None else None)
        message = await self._repo.add_message(
            conversation.id, role="user", kind="question", text=question,
            run_id=submitted.run_id, scope=params or None)
        retitled: str | None = None
        if conversation.title_source == "default":
            title = auto_title(question)
            if await self._repo.title_from_question(conversation.id, title):
                retitled = title
        return Posted(conversation.id, message.id, submitted.run_id, submitted.outbox_id,
                      retitled=retitled)

    async def messages(self, conversation_id: str, user_id: str, *, after_seq: int = 0,
                       limit: int = 200) -> list[ConversationMessageRow]:
        await self.get(conversation_id, user_id)
        return await self._repo.messages(conversation_id, after_seq=after_seq, limit=limit)

    async def run_ids(self, conversation_id: str, user_id: str) -> Sequence[str]:
        await self.get(conversation_id, user_id)
        return [r.id for r in await self._repo.runs(conversation_id)]
