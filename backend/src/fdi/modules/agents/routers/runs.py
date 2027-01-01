"""`/api/v1/agent-runs`: an Invitee's Agent runs (S6, design §8.5).

    GET  /agent-runs                              mine, newest first
    GET  /agent-runs/{id}                         status, usage and cost, result
    GET  /agent-runs/{id}/tasks                   its Agent tasks
    GET  /agent-runs/{id}/events                  a page of Run events (replay),
                                                  or -- `Accept: text/event-stream`
                                                  -- the live SSE stream
    POST /agent-runs/{id}/cancel                  stop it; nothing written after
    POST /agent-runs/{id}/resume                  re-run a failed run from its checkpoint
    POST /agent-runs/{id}/approvals/{approval_id} approve or reject

A run belongs to the Invitee who submitted it: anyone else's is a plain 404,
the same answer as no run, so ids do not leak (unlike Public filings, runs
are per-Invitee activity).

The SSE stream resumes from `Last-Event-ID` (or `?after=`) with no gap and
no duplicate: events are rows with a gap-free per-run sequence number, and
the stream only ever reads the table. A Postgres NOTIFY wakes it; without
one it polls. It ends once the run is finished and every event is sent.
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
from sqlalchemy import select

from fdi.core.config import get_settings
from fdi.infrastructure.db.engine import SessionDep, SessionFactoryDep
from fdi.modules.agents.dependencies import RunEventNotifierDep
from fdi.modules.agents.domain.runtime import (
    APPROVAL_NOTE_MAX_CHARS,
    TERMINAL_RUN_STATUSES,
    RunStatus,
)
from fdi.modules.agents.infrastructure.notify import RunEventNotifier
from fdi.modules.agents.models import AgentApprovalRow, AgentEventRow, AgentRunRow
from fdi.modules.agents.repositories.runs import AgentRunRepository
from fdi.modules.agents.runtime.runs import AgentRunService
from fdi.modules.agents.runtime.specs import RunConflict, RunNotFound, RunRejected
from fdi.modules.audit import audited, record_audit
from fdi.modules.audit.domain.events import ActorKind, AuditPath, clip
from fdi.modules.documents import RegistryRepository
from fdi.modules.identity import CurrentUserDep
from fdi.modules.jobs import IdempotencyDep, JobDispatcherDep
from fdi.modules.usage import UsagePrices

router = APIRouter(prefix="/agent-runs", tags=["agent-runs"])

_TERMINAL = frozenset(s.value for s in TERMINAL_RUN_STATUSES)
# Sent while nothing happens, so proxies and browsers keep the stream open.
KEEPALIVE_SECONDS = 15.0
# How often a stream re-reads the table when no NOTIFY listener is running.
POLL_SECONDS = 1.0
EVENT_PAGE = 200


class UsageOut(BaseModel):
    steps: int
    dispatches: int
    tool_calls: int
    input_tokens: int
    output_tokens: int
    llm_calls: int
    cost_inr: float
    duration_s: float | None


class ApprovalOut(BaseModel):
    approval_id: str
    action: str
    arguments_summary: str
    status: str
    decided_at: datetime | None
    # UX4 (#85): what the Invitee wrote with their decision.
    note: str | None = None


class AgentRunOut(BaseModel):
    run_id: str
    status: str
    graph: str
    request: str
    intent: str | None
    company_id: str | None
    conversation_id: str | None
    api_job_id: str | None
    stop_reason: str | None
    error: str | None
    cancel_requested: bool
    budget: dict[str, object]
    usage: UsageOut
    result: object | None
    approvals: list[ApprovalOut]
    last_event_seq: int
    # 1 for a run delivered once; each resume or re-dispatch adds one.
    dispatch_version: int = 1
    correlation_id: str
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class AgentRunSummaryOut(BaseModel):
    run_id: str
    status: str
    graph: str
    request: str
    stop_reason: str | None
    created_at: datetime
    finished_at: datetime | None
    # S9: what the activity list shows without opening each run.
    intent: str | None = None
    company_id: str | None = None
    conversation_id: str | None = None
    tool_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    # 1 for a run delivered once; each resume or re-dispatch adds one.
    dispatch_version: int = 1
    started_at: datetime | None = None


class AgentRunListOut(BaseModel):
    runs: list[AgentRunSummaryOut]


class AgentTaskOut(BaseModel):
    task_id: str
    specialist: str
    description: str
    status: str
    dependencies: list[str]
    tool_calls: int
    attempts: int
    result_ref: str | None
    error: str | None
    started_at: datetime | None
    finished_at: datetime | None


class AgentTaskListOut(BaseModel):
    tasks: list[AgentTaskOut]


class RunEventOut(BaseModel):
    seq: int
    type: str
    payload: dict[str, object]
    created_at: datetime


class RunEventPageOut(BaseModel):
    run_id: str
    events: list[RunEventOut]
    # Pass as `after` for the next page.
    next_after: int
    finished: bool


class ApprovalDecisionIn(BaseModel):
    decision: Literal["approve", "reject"]
    # UX4 (#85): an optional note, kept on the Approval, in its
    # `approval.decided` Run event and in the Audit event.
    note: str | None = Field(default=None, max_length=APPROVAL_NOTE_MAX_CHARS)


def _not_found(run_id: str) -> HTTPException:
    return HTTPException(status_code=404, detail=f"agent run {run_id} not found")


async def _owned(session: SessionDep, run_id: str, user_id: str) -> AgentRunRow:
    run = await AgentRunRepository(session).get_for_user(run_id, user_id)
    if run is None:
        raise _not_found(run_id)
    return run


async def _run_out(session: SessionDep, run: AgentRunRow) -> AgentRunOut:
    settings = get_settings()
    # Registry R3: each call at its model config's price (`usage_cost_usd`).
    spend = await RegistryRepository(session).run_cost_by_source(
        run.id, prices=UsagePrices.from_settings(settings))
    cost = sum(r["cost_usd"] for r in spend) * settings.usd_to_inr_rate
    duration = None
    if run.started_at is not None:
        end = run.finished_at or run.updated_at
        duration = max((end - run.started_at).total_seconds(), 0.0)
    approvals = await AgentRunRepository(session).approvals(run.id)
    return AgentRunOut(
        run_id=run.id, status=run.status, graph=run.graph, request=run.request,
        intent=run.intent, company_id=run.company_id, conversation_id=run.conversation_id,
        api_job_id=run.api_job_id, stop_reason=run.stop_reason, error=run.error,
        cancel_requested=run.cancel_requested_at is not None, budget=dict(run.budget),
        usage=UsageOut(
            steps=run.steps, dispatches=run.dispatches, tool_calls=run.tool_calls,
            input_tokens=run.input_tokens, output_tokens=run.output_tokens,
            llm_calls=sum(r["call_count"] for r in spend), cost_inr=round(cost, 6),
            duration_s=duration,
        ),
        result=run.result,
        approvals=[ApprovalOut(approval_id=a.id, action=a.action,
                               arguments_summary=a.arguments_summary, status=a.status,
                               decided_at=a.decided_at, note=a.note) for a in approvals],
        last_event_seq=run.last_event_seq, dispatch_version=run.dispatch_version,
        correlation_id=run.correlation_id,
        created_at=run.created_at, started_at=run.started_at, finished_at=run.finished_at,
    )


def _event_out(row: AgentEventRow) -> RunEventOut:
    return RunEventOut(seq=row.seq, type=row.type, payload=dict(row.payload),
                       created_at=row.created_at)


@router.get("", response_model=AgentRunListOut)
async def list_runs(
    session: SessionDep, user_id: CurrentUserDep,
    status_: Annotated[RunStatus | None, Query(alias="status")] = None,
    company_id: str | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> AgentRunListOut:
    rows = await AgentRunRepository(session).list_for_user(
        user_id, status=status_.value if status_ else None, company_id=company_id, limit=limit)
    return AgentRunListOut(runs=[
        AgentRunSummaryOut(run_id=r.id, status=r.status, graph=r.graph, request=r.request,
                           stop_reason=r.stop_reason, created_at=r.created_at,
                           finished_at=r.finished_at, intent=r.intent, company_id=r.company_id,
                           conversation_id=r.conversation_id, tool_calls=r.tool_calls,
                           input_tokens=r.input_tokens, output_tokens=r.output_tokens,
                           dispatch_version=r.dispatch_version, started_at=r.started_at)
        for r in rows
    ])


@router.get("/{run_id}", response_model=AgentRunOut)
async def get_run(run_id: str, session: SessionDep, user_id: CurrentUserDep) -> AgentRunOut:
    return await _run_out(session, await _owned(session, run_id, user_id))


@router.get("/{run_id}/tasks", response_model=AgentTaskListOut)
async def get_tasks(run_id: str, session: SessionDep, user_id: CurrentUserDep) -> AgentTaskListOut:
    await _owned(session, run_id, user_id)
    tasks = await AgentRunRepository(session).tasks(run_id)
    return AgentTaskListOut(tasks=[
        AgentTaskOut(task_id=t.id, specialist=t.specialist, description=t.description,
                     status=t.status, dependencies=list(t.dependencies),
                     tool_calls=t.tool_calls, attempts=t.attempts, result_ref=t.result_ref,
                     error=t.error, started_at=t.started_at, finished_at=t.finished_at)
        for t in tasks
    ])


def _wants_stream(request: Request, stream: bool | None) -> bool:
    if stream is not None:
        return stream
    return "text/event-stream" in request.headers.get("accept", "")


@router.get("/{run_id}/events", response_model=None,
            responses={200: {"model": RunEventPageOut, "description": "A page of events, or "
                             "with `Accept: text/event-stream` the live SSE stream."}})
async def get_events(
    run_id: str,
    request: Request,
    session: SessionDep,
    session_factory: SessionFactoryDep,
    notifier: RunEventNotifierDep,
    user_id: CurrentUserDep,
    after: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=1000)] = 500,
    stream: bool | None = None,
    last_event_id: Annotated[str | None, Header()] = None,
) -> RunEventPageOut | StreamingResponse:
    """A page of the run's events after `after` -- or, asked for
    `text/event-stream` (or `?stream=true`), the live stream from there.
    `Last-Event-ID` (what a reconnecting EventSource sends) wins over
    `after`."""
    run = await _owned(session, run_id, user_id)
    if last_event_id is not None:
        try:
            after = max(int(last_event_id), 0)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Last-Event-ID must be an integer") \
                from exc
    if not _wants_stream(request, stream):
        rows = await AgentRunRepository(session).events(run_id, after_seq=after, limit=limit)
        next_after = rows[-1].seq if rows else after
        return RunEventPageOut(
            run_id=run_id, events=[_event_out(r) for r in rows], next_after=next_after,
            finished=run.status in _TERMINAL and next_after >= run.last_event_seq,
        )
    await session.close()  # the stream reads with its own short sessions
    listener = notifier if isinstance(notifier, RunEventNotifier) else None
    return StreamingResponse(
        _event_stream(request, session_factory, listener, run_id, after),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            # Tell nginx-style proxies not to buffer (Caddy flushes SSE itself).
            "X-Accel-Buffering": "no",
        },
    )


def _sse(row: AgentEventRow, run_id: str) -> str:
    data = json.dumps({"run_id": run_id, "seq": row.seq, "type": row.type,
                       "payload": row.payload, "created_at": row.created_at.isoformat()},
                      default=str)
    return f"id: {row.seq}\nevent: {row.type}\ndata: {data}\n\n"


async def _event_stream(
    request: Request, session_factory: SessionFactoryDep, notifier: RunEventNotifier | None,
    run_id: str, after: int,
) -> AsyncIterator[str]:
    last = after
    last_write = time.monotonic()
    yield "retry: 3000\n\n"
    while True:
        if await request.is_disconnected():
            return
        async with session_factory() as s:
            repo = AgentRunRepository(s)
            rows = await repo.events(run_id, after_seq=last, limit=EVENT_PAGE)
            run = await repo.get(run_id)
        for row in rows:
            yield _sse(row, run_id)
            last = row.seq
            last_write = time.monotonic()
        if len(rows) == EVENT_PAGE:
            continue  # more already waiting
        if run is None or (run.status in _TERMINAL and last >= run.last_event_seq):
            return
        if notifier is not None and notifier.connected:
            woke = await notifier.wait(run_id, KEEPALIVE_SECONDS)
        else:
            await asyncio.sleep(POLL_SECONDS)
            woke = False
        if not woke and time.monotonic() - last_write >= KEEPALIVE_SECONDS:
            yield ": keep-alive\n\n"
            last_write = time.monotonic()


def _refused(exc: Exception) -> HTTPException:
    if isinstance(exc, RunNotFound):
        return HTTPException(status_code=404, detail=str(exc))
    return HTTPException(status_code=409, detail=str(exc))


def _audit_run(session: SessionDep, user_id: str, action: str, run: AgentRunRow,
               summary: str, details: dict[str, object] | None = None) -> None:
    record_audit(
        session, action=action, path=AuditPath.RESEARCH, subject_type="agent_run",
        subject_id=run.id, company_id=run.company_id, user_id=user_id,
        actor_kind=ActorKind.USER, summary=summary,
        details={"agent_run_id": run.id, "graph": run.graph, "status": run.status}
        | (details or {}),
    )


@router.post("/{run_id}/cancel", response_model=AgentRunOut,
             status_code=status.HTTP_202_ACCEPTED)
@audited("agent_run.cancelled")
async def cancel_run(run_id: str, session: SessionDep, user_id: CurrentUserDep) -> AgentRunOut:
    """Stop the run. Queued or waiting on an Approval: cancelled now. Running:
    its worker stops before its next model call or tool call and writes
    nothing more (`cancel_requested` until then)."""
    try:
        run = await AgentRunService.cancel(session, run_id, user_id)
    except (RunNotFound, RunConflict) as exc:
        await session.rollback()
        raise _refused(exc) from exc
    _audit_run(session, user_id, "agent_run.cancelled", run,
               f"cancelled the agent run for: {clip(run.request, 200)}")
    await session.commit()
    return await _run_out(session, run)


@router.post("/{run_id}/resume", response_model=AgentRunOut,
             status_code=status.HTTP_202_ACCEPTED)
@audited("agent_run.resumed")
async def resume_run(
    run_id: str, session: SessionDep, dispatcher: JobDispatcherDep, user_id: CurrentUserDep,
    idempotency: IdempotencyDep,
) -> AgentRunOut | Response:
    """Re-run a FAILED run from its last checkpoint: completed steps are not
    repeated."""
    if (again := await idempotency.replay(session, None)) is not None:
        return again.response()
    try:
        run, outbox_id = await AgentRunService.resume(session, run_id, user_id)
    except (RunNotFound, RunConflict) as exc:
        await session.rollback()
        raise _refused(exc) from exc
    _audit_run(session, user_id, "agent_run.resumed", run,
               f"resumed the agent run for: {clip(run.request, 200)}")
    resumed = await _run_out(session, run)
    await idempotency.record(session, status_code=status.HTTP_202_ACCEPTED, body=resumed)
    await session.commit()
    await dispatcher.flush([outbox_id])
    return resumed


@router.post("/{run_id}/approvals/{approval_id}", response_model=AgentRunOut,
             status_code=status.HTTP_202_ACCEPTED)
@audited("approval.decided")
async def decide_approval(
    run_id: str, approval_id: str, body: ApprovalDecisionIn, session: SessionDep,
    dispatcher: JobDispatcherDep, user_id: CurrentUserDep, response: Response,
) -> AgentRunOut:
    """Approve or reject the run's pending Approval, with an optional note;
    the run resumes. On approve the action is taken; on reject it is not, and
    the run stops with what it has (`completed_partial`, `approval_rejected`)."""
    try:
        run, outbox_id = await AgentRunService.decide_approval(
            session, run_id, approval_id, user_id=user_id, approve=body.decision == "approve",
            note=body.note)
    except (RunNotFound, RunConflict) as exc:
        await session.rollback()
        raise _refused(exc) from exc
    except RunRejected as exc:
        await session.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    # A column read, not an ORM load: nothing stale enters the identity map.
    decided = (await session.execute(
        select(AgentApprovalRow.action, AgentApprovalRow.note)
        .where(AgentApprovalRow.id == approval_id)
    )).one_or_none()
    requested, note = (decided[0], decided[1]) if decided is not None else (None, None)
    verb = "approved" if body.decision == "approve" else "rejected"
    details: dict[str, object] = {"agent_run_id": run.id, "decision": verb,
                                  "action": requested}
    if note is not None:
        details["note"] = note
    record_audit(
        session, action="approval.decided", path=AuditPath.RESEARCH,
        subject_type="agent_approval", subject_id=approval_id, company_id=run.company_id,
        user_id=user_id, actor_kind=ActorKind.USER,
        summary=f"{verb} the agent's request to {requested or 'act'}",
        details=details,
    )
    await session.commit()
    await dispatcher.flush([outbox_id])
    return await _run_out(session, run)
