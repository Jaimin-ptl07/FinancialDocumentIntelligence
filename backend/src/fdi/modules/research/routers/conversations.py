"""`/api/v1/conversations`: an Invitee's Conversations (S7, design §8.4).

    POST   /conversations                       start one (about zero or more Companies)
    GET    /conversations                       mine, most recently active first;
                                                search (q), Company filter, cursor pages
    GET    /conversations/{id}                  one
    PATCH  /conversations/{id}                  rename, or change its Company scope
    DELETE /conversations/{id}                  delete (in-flight runs are cancelled)
    POST   /conversations/{id}/messages         ask -> {conversation_id, message_id,
                                                        run_id, status: queued}
    GET    /conversations/{id}/messages         the thread, in order
    GET    /conversations/{id}/events           Run events across its runs (page or SSE),
                                                with the answer streamed (UX3, ADR-0019)

Each question is an Agent run of the supervisor graph, admitted exactly like
`/ask` (`submit_job`: the same per-Invitee concurrency limit and daily quota,
one admission path), so its answer is also an API job body. A Conversation
belongs to its Invitee: anyone else's is a 404, the same as none.
"""

import asyncio
import json
import time
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Header, HTTPException, Query, Request, Response, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from fdi.infrastructure.db.engine import SessionDep, SessionFactoryDep
from fdi.modules.agents.dependencies import (
    AgentBudgetDep,
    AgentClientDep,
    AgentGraphsDep,
    RunEventNotifierDep,
)
from fdi.modules.agents.domain.conversations import (
    MAX_SCOPE_COMPANIES,
    ChatInputError,
    decode_page_cursor,
    encode_page_cursor,
    scope_company_ids,
)
from fdi.modules.agents.domain.runtime import TERMINAL_RUN_STATUSES
from fdi.modules.agents.infrastructure.notify import RunEventNotifier
from fdi.modules.agents.models import ConversationMessageRow, ConversationRow
from fdi.modules.agents.repositories.conversations import ConversationRepository
from fdi.modules.agents.repositories.runs import AgentRunRepository
from fdi.modules.agents.runtime.specs import RunNotFound, RunRejected
from fdi.modules.audit import audited, record_audit
from fdi.modules.audit.domain.events import ActorKind, AuditPath, clip
from fdi.modules.identity import CurrentUserDep
from fdi.modules.jobs import JobDispatcherDep, RateLimitsDep, submit_job
from fdi.modules.research.services.conversations import ConversationService, Posted
from fdi.modules.research.supervisor.graph import SUPERVISOR_GRAPH
from fdi.observability.correlation import CorrelationIdDep

router = APIRouter(prefix="/conversations", tags=["conversations"])

_TERMINAL = frozenset(s.value for s in TERMINAL_RUN_STATUSES)
KEEPALIVE_SECONDS = 15.0
POLL_SECONDS = 1.0

_FY = Annotated[str, Field(pattern=r"^FY\d{4}(-\d{2})?$")]
_CompanyId = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
# Answer deltas are only worth replaying while their run is still writing:
# a finished run's `answer.completed` carries the whole stored message.
_LIVE_ONLY = ("answer.delta",)


class ConversationIn(BaseModel):
    """Without a title the Conversation takes its first question as one.
    `company_ids` is its scope (one or more Companies); `company_id` is the
    single-Company form it replaces, still accepted."""

    title: str | None = Field(default=None, max_length=200)
    company_id: _CompanyId | None = None
    company_ids: list[_CompanyId] | None = Field(default=None, max_length=MAX_SCOPE_COMPANIES)


class ConversationPatchIn(BaseModel):
    """Rename, or change the Companies the next questions are about (an empty
    list widens it to every Report FDI holds). At least one of the two."""

    title: str | None = Field(default=None, min_length=1, max_length=200)
    company_ids: list[_CompanyId] | None = Field(default=None, max_length=MAX_SCOPE_COMPANIES)


class MessageContext(BaseModel):
    fiscal_years: list[_FY] = Field(default_factory=list, max_length=10)
    basis: Literal["consolidated", "standalone"] | None = None


class MessageIn(BaseModel):
    message: str = Field(min_length=1, max_length=4_000)
    context: MessageContext = Field(default_factory=MessageContext)


class ConversationOut(BaseModel):
    conversation_id: str
    title: str
    # The scope's first Company (the single-Company form), and the scope.
    company_id: str | None
    company_ids: list[str] = Field(default_factory=list)
    messages: int
    created_at: datetime
    updated_at: datetime


class ConversationListOut(BaseModel):
    conversations: list[ConversationOut]
    # Pass as `cursor` for the next (older) page; None on the last page.
    next_cursor: str | None = None


class MessageOut(BaseModel):
    message_id: str
    seq: int
    role: str
    kind: str
    text: str
    run_id: str | None
    run_status: str | None = None
    claims: list[dict[str, object]] = Field(default_factory=list)
    not_verified: list[dict[str, object]] = Field(default_factory=list)
    citations: list[dict[str, object]] = Field(default_factory=list)
    scope: dict[str, object] | None = None
    created_at: datetime


class MessageListOut(BaseModel):
    conversation_id: str
    messages: list[MessageOut]


class PostedOut(BaseModel):
    conversation_id: str
    message_id: str
    run_id: str
    job_id: str
    status: str = "queued"
    # Set when this first question gave the Conversation its title.
    title: str | None = None


class ConversationEventOut(BaseModel):
    id: str
    run_id: str
    seq: int
    type: str
    payload: dict[str, object]
    created_at: datetime


class ConversationEventPageOut(BaseModel):
    conversation_id: str
    events: list[ConversationEventOut]
    finished: bool


def _refused(exc: Exception) -> HTTPException:
    if isinstance(exc, RunNotFound):
        return HTTPException(status_code=404, detail=str(exc))
    return HTTPException(status_code=422, detail=str(exc))


def _conversation_out(c: ConversationRow) -> ConversationOut:
    ids = list(c.company_ids or ([c.company_id] if c.company_id else []))
    return ConversationOut(conversation_id=c.id, title=c.title, company_id=c.company_id,
                           company_ids=ids, messages=c.last_seq,
                           created_at=c.created_at, updated_at=c.updated_at)


def _message_out(m: ConversationMessageRow, run_status: str | None) -> MessageOut:
    return MessageOut(
        message_id=m.id, seq=m.seq, role=m.role, kind=m.kind, text=m.text, run_id=m.run_id,
        run_status=run_status, claims=list(m.claims or []), not_verified=list(m.not_verified or []),
        citations=list(m.citations or []), scope=m.scope, created_at=m.created_at,
    )


def _audit(session: SessionDep, user_id: str, action: str, row: ConversationRow,
           summary: str, details: dict[str, object] | None = None) -> None:
    record_audit(
        session, action=action, path=AuditPath.RESEARCH, subject_type="conversation",
        subject_id=row.id, company_id=row.company_id, user_id=user_id,
        actor_kind=ActorKind.USER, summary=summary, details=details,
    )


@router.post("", response_model=ConversationOut, status_code=status.HTTP_201_CREATED)
@audited("conversation.created")
async def create_conversation(body: ConversationIn, session: SessionDep,
                              user_id: CurrentUserDep) -> ConversationOut:
    try:
        row = await ConversationService(session).create(
            user_id, title=body.title,
            company_ids=scope_company_ids(body.company_ids, body.company_id))
    except (RunRejected, ChatInputError) as exc:
        await session.rollback()
        raise _refused(exc) from exc
    _audit(session, user_id, "conversation.created", row,
           f"started the Conversation {row.title}",
           {"title": row.title, "company_ids": list(row.company_ids or [])})
    await session.commit()
    return _conversation_out(row)


@router.get("", response_model=ConversationListOut)
async def list_conversations(
    session: SessionDep, user_id: CurrentUserDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    q: Annotated[str | None, Query(max_length=200,
                                   description="contained in the title or a message")] = None,
    company_id: Annotated[str | None, Query(pattern=r"^[A-Za-z0-9_-]{1,64}$",
                                            description="its scope includes this Company")]
    = None,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
) -> ConversationListOut:
    try:
        after = decode_page_cursor(cursor) if cursor else None
    except ChatInputError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    page = await ConversationService(session).search(user_id, limit=limit, query=q,
                                                     company_id=company_id, after=after)
    return ConversationListOut(
        conversations=[_conversation_out(r) for r in page.conversations],
        next_cursor=encode_page_cursor(page.next_cursor) if page.next_cursor else None)


@router.get("/{conversation_id}", response_model=ConversationOut)
async def get_conversation(conversation_id: str, session: SessionDep,
                           user_id: CurrentUserDep) -> ConversationOut:
    try:
        return _conversation_out(await ConversationService(session).get(conversation_id, user_id))
    except RunNotFound as exc:
        raise _refused(exc) from exc


@router.patch("/{conversation_id}", response_model=ConversationOut)
@audited("conversation.renamed", "conversation.scope_changed")
async def update_conversation(conversation_id: str, body: ConversationPatchIn,
                              session: SessionDep, user_id: CurrentUserDep) -> ConversationOut:
    """Rename and/or re-scope. One Audit event: `conversation.scope_changed`
    when the scope was given (its details carry the title too), else
    `conversation.renamed`."""
    if body.title is None and body.company_ids is None:
        raise HTTPException(status_code=422, detail="give a title or company_ids")
    service = ConversationService(session)
    try:
        row = await service.get(conversation_id, user_id)
        if body.title is not None:
            row = await service.rename(conversation_id, user_id, body.title)
        if body.company_ids is not None:
            row = await service.set_scope(conversation_id, user_id, body.company_ids)
    except RunRejected as exc:
        await session.rollback()
        raise _refused(exc) from exc
    if body.company_ids is not None:
        ids = list(row.company_ids or [])
        _audit(session, user_id, "conversation.scope_changed", row,
               f"set the Conversation {row.title} to {len(ids)} Compan"
               f"{'y' if len(ids) == 1 else 'ies'}",
               {"title": row.title, "company_ids": ids})
    else:
        _audit(session, user_id, "conversation.renamed", row,
               f"renamed a Conversation to {row.title}", {"title": row.title})
    await session.commit()
    return _conversation_out(row)


@router.delete("/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT)
@audited("conversation.deleted")
async def delete_conversation(conversation_id: str, session: SessionDep,
                              user_id: CurrentUserDep) -> Response:
    service = ConversationService(session)
    try:
        row = await service.get(conversation_id, user_id)
        title, company_id = row.title, row.company_id
        await service.delete(conversation_id, user_id)
    except RunRejected as exc:
        await session.rollback()
        raise _refused(exc) from exc
    record_audit(
        session, action="conversation.deleted", path=AuditPath.RESEARCH,
        subject_type="conversation", subject_id=conversation_id, company_id=company_id,
        user_id=user_id, actor_kind=ActorKind.USER,
        summary=f"deleted the Conversation {title}", details={"title": title},
    )
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{conversation_id}/messages", response_model=PostedOut,
             status_code=status.HTTP_202_ACCEPTED)
@audited("conversation.message_posted")
async def post_message(
    conversation_id: str, body: MessageIn, session: SessionDep, user_id: CurrentUserDep,
    agent_client: AgentClientDep, dispatcher: JobDispatcherDep, limits: RateLimitsDep,
    budget: AgentBudgetDep, graphs: AgentGraphsDep, correlation_id: CorrelationIdDep,
    response: Response,
) -> PostedOut:
    """Ask a question in the Conversation: it becomes an Agent run of the
    supervisor, admitted like `/ask`; the answer is written back as the
    next message when the run finishes (follow `/events`)."""
    if agent_client is None:
        raise HTTPException(
            status_code=503,
            detail="conversations are not configured: missing agent_client "
                   "(set FDI_GPT_ENDPOINT/FDI_GPT_KEY)")
    service = ConversationService(session)
    try:
        conversation = await service.get(conversation_id, user_id)
    except RunNotFound as exc:
        raise _refused(exc) from exc
    posted: list[Posted] = []

    async def enqueue(job_id: str) -> str:
        result = await service.post(
            conversation_id, user_id, text=body.message, spec=graphs[SUPERVISOR_GRAPH],
            base_budget=budget, correlation_id=correlation_id,
            context=body.context.model_dump(exclude_none=True), api_job_id=job_id,
            spend_cap=limits.spend)
        posted.append(result)
        details: dict[str, object] = {
            "agent_run_id": result.run_id, "message_id": result.message_id,
            "job_id": job_id, "question": body.message,
            "company_ids": list(conversation.company_ids or [])}
        if result.retitled is not None:
            details["auto_title"] = result.retitled
        _audit(session, user_id, "conversation.message_posted", conversation,
               f"asked: {clip(body.message, 200)}", details)
        return result.outbox_id

    try:
        accepted = await submit_job(
            session, dispatcher, limits, response, user_id=user_id, kind="ask",
            params={"question": body.message, "conversation_id": conversation_id},
            correlation_id=correlation_id, enqueue=enqueue)
    except RunRejected as exc:
        raise _refused(exc) from exc
    p = posted[0]
    return PostedOut(conversation_id=p.conversation_id, message_id=p.message_id,
                     run_id=p.run_id, job_id=accepted.job_id, title=p.retitled)


@router.get("/{conversation_id}/messages", response_model=MessageListOut)
async def list_messages(
    conversation_id: str, session: SessionDep, user_id: CurrentUserDep,
    after: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
) -> MessageListOut:
    service = ConversationService(session)
    try:
        rows = await service.messages(conversation_id, user_id, after_seq=after, limit=limit)
    except RunNotFound as exc:
        raise _refused(exc) from exc
    repo = AgentRunRepository(session)
    statuses: dict[str, str] = {}
    for m in rows:
        if m.run_id and m.run_id not in statuses:
            run = await repo.get(m.run_id)
            if run is not None:
                statuses[m.run_id] = run.status
    return MessageListOut(conversation_id=conversation_id, messages=[
        _message_out(m, statuses.get(m.run_id) if m.run_id else None) for m in rows])


def _parse_cursor(value: str | None) -> tuple[str, int] | None:
    if not value or ":" not in value:
        return None
    run_id, _, seq = value.rpartition(":")
    try:
        return run_id, max(int(seq), 0)
    except ValueError:
        return None


async def _events_after(session_factory: SessionFactoryDep, conversation_id: str,
                        cursor: tuple[str, int] | None, limit: int
                        ) -> tuple[list[ConversationEventOut], bool, str | None]:
    """Events of the Conversation's runs in run order, after `cursor`
    (run id, seq); whether every run is finished and drained; and the run a
    stream should wait on next."""
    out: list[ConversationEventOut] = []
    async with session_factory() as s:
        conversations = ConversationRepository(s)
        runs = await conversations.runs(conversation_id)
        repo = AgentRunRepository(s)
        ids = [r.id for r in runs]
        start = 0
        after_seq = 0
        if cursor is not None and cursor[0] in ids:
            start, after_seq = ids.index(cursor[0]), cursor[1]
        waiting: str | None = None
        for i, run in enumerate(runs[start:], start):
            rows = await repo.events(
                run.id, after_seq=after_seq if i == start else 0, limit=limit - len(out),
                exclude_types=_LIVE_ONLY if run.status in _TERMINAL else ())
            for r in rows:
                payload = dict(r.payload)
                if r.type == "answer.completed":
                    answer = await conversations.answer_for_run(run.id)
                    if answer is not None:
                        payload["message"] = _message_out(answer, run.status).model_dump(
                            mode="json")
                out.append(ConversationEventOut(
                    id=f"{run.id}:{r.seq}", run_id=run.id, seq=r.seq, type=r.type,
                    payload=payload, created_at=r.created_at))
            if run.status not in _TERMINAL and waiting is None:
                waiting = run.id
            if len(out) >= limit:
                return out, False, waiting
        finished = all(r.status in _TERMINAL for r in runs)
        return out, finished, waiting


@router.get("/{conversation_id}/events", response_model=None,
            responses={200: {"model": ConversationEventPageOut,
                             "description": "A page of events, or with "
                             "`Accept: text/event-stream` the live SSE stream."}})
async def conversation_events(
    conversation_id: str, request: Request, session: SessionDep,
    session_factory: SessionFactoryDep, notifier: RunEventNotifierDep, user_id: CurrentUserDep,
    after: str | None = None, stream: bool | None = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 500,
    last_event_id: Annotated[str | None, Header()] = None,
) -> ConversationEventPageOut | StreamingResponse:
    """Run events across every run of the Conversation, in order. Event ids
    are `{run_id}:{seq}`; pass one as `after` (or `Last-Event-ID`) to resume."""
    try:
        await ConversationService(session).get(conversation_id, user_id)
    except RunNotFound as exc:
        raise _refused(exc) from exc
    cursor = _parse_cursor(last_event_id or after)
    wants_stream = stream if stream is not None else \
        "text/event-stream" in request.headers.get("accept", "")
    if not wants_stream:
        events, finished, _ = await _events_after(session_factory, conversation_id, cursor,
                                                  limit)
        return ConversationEventPageOut(conversation_id=conversation_id, events=events,
                                        finished=finished and len(events) < limit)
    await session.close()
    listener = notifier if isinstance(notifier, RunEventNotifier) else None
    return StreamingResponse(
        _stream(request, session_factory, listener, conversation_id, cursor),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


async def _stream(request: Request, session_factory: SessionFactoryDep,
                  notifier: RunEventNotifier | None, conversation_id: str,
                  cursor: tuple[str, int] | None) -> AsyncIterator[str]:
    last_write = time.monotonic()
    yield "retry: 3000\n\n"
    while True:
        if await request.is_disconnected():
            return
        events, finished, waiting = await _events_after(session_factory, conversation_id,
                                                        cursor, 200)
        for e in events:
            data = json.dumps(e.model_dump(mode="json"), default=str)
            yield f"id: {e.id}\nevent: {e.type}\ndata: {data}\n\n"
            cursor = (e.run_id, e.seq)
            last_write = time.monotonic()
        if len(events) == 200:
            continue
        if finished:
            return
        if notifier is not None and notifier.connected and waiting is not None:
            woke = await notifier.wait(waiting, KEEPALIVE_SECONDS)
        else:
            await asyncio.sleep(POLL_SECONDS)
            woke = False
        if not woke and time.monotonic() - last_write >= KEEPALIVE_SECONDS:
            yield ": keep-alive\n\n"
            last_write = time.monotonic()
