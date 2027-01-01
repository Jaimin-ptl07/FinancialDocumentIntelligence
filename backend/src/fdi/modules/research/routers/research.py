"""`/api/v1/` Research sessions, their saved results, and Research reports
(S8, design §8.2 / §8.6, ADR-0013).

    POST   /research                            save an investigation (optionally a
                                                Conversation, whose answers it imports)
    GET    /research                            mine, most recently active first
    GET    /research/{id}                       one
    PATCH  /research/{id}                       rename, describe, archive
    DELETE /research/{id}                       delete (in-flight runs are cancelled)
    GET    /research/{id}/findings              its Findings
    GET    /research/{id}/findings/{finding_id} one Finding
    GET    /research/{id}/evidence              its Evidence snapshots
    GET    /research/{id}/results               its saved Metric and comparison results
    POST   /research/{id}/messages              extend it: a follow-up question in its
                                                Conversation -> {run_id, ...}, 202
    GET    /companies/{company_id}/research     my sessions about one Company
    GET    /analytics/results/{id}              one saved Metric result
    GET    /comparisons/results/{id}            one saved comparison result
    POST   /research-reports                    generate one from a session -> 202
    GET    /research-reports                    mine (optionally one session's)
    GET    /research-reports/{id}               one: status, structured body, exports
    GET    /research-reports/{id}/export        ?format=markdown|html: a presigned
                                                download URL (or ?download=true: the file)

Everything belongs to the Invitee who created it: anyone else gets 404, the
same as for something that does not exist. Generating a report and extending
a session are admitted like `/ask` (one admission path, the same limits).
"""

from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Response, status

from fdi.core.config import get_settings
from fdi.infrastructure.db.engine import SessionDep
from fdi.modules.agents import (
    AgentBudgetDep,
    AgentClientDep,
    AgentGraphsDep,
    RunNotFound,
    RunRejected,
)
from fdi.modules.audit import audited, record_audit
from fdi.modules.audit.domain.events import ActorKind, AuditPath, clip
from fdi.modules.documents import StoreDep
from fdi.modules.identity import CurrentUserDep
from fdi.modules.jobs import (
    IdempotencyDep,
    JobAccepted,
    JobDispatcherDep,
    RateLimitsDep,
    submit_job,
)
from fdi.modules.research.models import ResearchReportRow
from fdi.modules.research.presenters import (
    analytics_out,
    comparison_out,
    finding_out,
    refused,
    report_out,
    session_out,
    snapshot_out,
)
from fdi.modules.research.repository import ResearchRepository
from fdi.modules.research.schemas import (
    AnalyticsResultOut,
    ComparisonResultOut,
    ExportOut,
    FindingListOut,
    FindingOut,
    Id,
    MessageIn,
    PostedOut,
    ReportAccepted,
    ReportIn,
    ReportListOut,
    ReportOut,
    ResultsOut,
    SessionIn,
    SessionListOut,
    SessionOut,
    SessionPatch,
    SnapshotListOut,
)
from fdi.modules.research.services.conversations import ConversationService, Posted
from fdi.modules.research.services.reports import (
    FORMATS,
    RESEARCH_REPORT_GRAPH,
    ReportSubmitted,
    submit_report,
)
from fdi.modules.research.services.sessions import ResearchService
from fdi.modules.research.supervisor.state import SUPERVISOR_GRAPH
from fdi.modules.retrieval import EmbedderDep, RetrievalService, VectorStoreDep
from fdi.observability.correlation import CorrelationIdDep

router = APIRouter(tags=["research"])


# --------------------------------------------------------------------------
# Research sessions
# --------------------------------------------------------------------------


def _audit(session: SessionDep, user_id: str, action: str, research_session_id: str,
           company_id: str | None, summary: str,
           details: dict[str, object] | None = None) -> None:
    record_audit(
        session, action=action, path=AuditPath.RESEARCH, subject_type="research_session",
        subject_id=research_session_id, company_id=company_id, user_id=user_id,
        actor_kind=ActorKind.USER, summary=summary, details=details,
    )


@router.post("/research", response_model=SessionOut, status_code=status.HTTP_201_CREATED)
@audited("research_session.created")
async def create_session(body: SessionIn, session: SessionDep, user_id: CurrentUserDep,
                         store: StoreDep, embedder: EmbedderDep,
                         vector_store: VectorStoreDep) -> SessionOut:
    retrieval = RetrievalService(session=session, store=store, embedder=embedder,
                                 vector_store=vector_store)
    try:
        row = await ResearchService(session).create(
            user_id, title=body.title, description=body.description,
            company_id=body.company_id, conversation_id=body.conversation_id,
            retrieval=retrieval)
    except RunRejected as exc:
        await session.rollback()
        raise refused(exc) from exc
    _audit(session, user_id, "research_session.created", row.id, row.company_id,
           f"saved the Research session {row.title}",
           {"title": row.title, "conversation_id": row.conversation_id})
    await session.commit()
    await session.refresh(row)
    return session_out(row)


@router.get("/research", response_model=SessionListOut)
async def list_sessions(session: SessionDep, user_id: CurrentUserDep,
                        company_id: Id | None = None,
                        limit: Annotated[int, Query(ge=1, le=200)] = 50) -> SessionListOut:
    rows = await ResearchService(session).list_for(user_id, company_id=company_id,
                                                   limit=limit)
    return SessionListOut(sessions=[session_out(r) for r in rows])


@router.get("/companies/{company_id}/research", response_model=SessionListOut)
async def company_sessions(company_id: str, session: SessionDep, user_id: CurrentUserDep,
                           limit: Annotated[int, Query(ge=1, le=200)] = 50) -> SessionListOut:
    rows = await ResearchService(session).list_for(user_id, company_id=company_id,
                                                   limit=limit)
    return SessionListOut(sessions=[session_out(r) for r in rows])


@router.get("/research/{session_id}", response_model=SessionOut)
async def get_session(session_id: str, session: SessionDep,
                      user_id: CurrentUserDep) -> SessionOut:
    try:
        return session_out(await ResearchService(session).get(session_id, user_id))
    except RunNotFound as exc:
        raise refused(exc) from exc


@router.patch("/research/{session_id}", response_model=SessionOut)
@audited("research_session.updated")
async def update_session(session_id: str, body: SessionPatch, session: SessionDep,
                         user_id: CurrentUserDep) -> SessionOut:
    try:
        row = await ResearchService(session).update(
            session_id, user_id, title=body.title, description=body.description,
            status=body.status)
    except RunRejected as exc:
        await session.rollback()
        raise refused(exc) from exc
    verb = "archived" if body.status == "archived" else "updated"
    _audit(session, user_id, "research_session.updated", session_id, row.company_id,
           f"{verb} the Research session {body.title or row.title}",
           body.model_dump(exclude_none=True))
    await session.commit()
    await session.refresh(row)
    return session_out(row)


@router.delete("/research/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
@audited("research_session.deleted")
async def delete_session(session_id: str, session: SessionDep,
                         user_id: CurrentUserDep) -> Response:
    service = ResearchService(session)
    try:
        row = await service.get(session_id, user_id)
        title, company_id = row.title, row.company_id
        await service.delete(session_id, user_id)
    except RunRejected as exc:
        await session.rollback()
        raise refused(exc) from exc
    _audit(session, user_id, "research_session.deleted", session_id, company_id,
           f"deleted the Research session {title}", {"title": title})
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/research/{session_id}/findings", response_model=FindingListOut)
async def list_findings(session_id: str, session: SessionDep,
                        user_id: CurrentUserDep) -> FindingListOut:
    try:
        rows = await ResearchService(session).findings(session_id, user_id)
    except RunNotFound as exc:
        raise refused(exc) from exc
    return FindingListOut(research_session_id=session_id,
                          findings=[finding_out(f) for f in rows])


@router.get("/research/{session_id}/findings/{finding_id}", response_model=FindingOut)
async def get_finding(session_id: str, finding_id: str, session: SessionDep,
                      user_id: CurrentUserDep) -> FindingOut:
    try:
        row = await ResearchService(session).finding(finding_id, user_id)
    except RunNotFound as exc:
        raise refused(exc) from exc
    if row.session_id != session_id:
        raise HTTPException(status_code=404, detail=f"finding {finding_id} not found")
    return finding_out(row)


@router.get("/research/{session_id}/evidence", response_model=SnapshotListOut)
async def list_evidence(session_id: str, session: SessionDep,
                        user_id: CurrentUserDep) -> SnapshotListOut:
    try:
        rows = await ResearchService(session).snapshots(session_id, user_id)
    except RunNotFound as exc:
        raise refused(exc) from exc
    return SnapshotListOut(research_session_id=session_id,
                           evidence=[snapshot_out(s) for s in rows])


@router.get("/research/{session_id}/results", response_model=ResultsOut)
async def list_results(session_id: str, session: SessionDep,
                       user_id: CurrentUserDep) -> ResultsOut:
    try:
        analytics, comparisons = await ResearchService(session).results(session_id, user_id)
    except RunNotFound as exc:
        raise refused(exc) from exc
    return ResultsOut(research_session_id=session_id,
                      analytics=[analytics_out(a) for a in analytics],
                      comparisons=[comparison_out(c) for c in comparisons])


@router.post("/research/{session_id}/messages", response_model=PostedOut,
             status_code=status.HTTP_202_ACCEPTED)
@audited("research_session.message_posted")
async def extend_session(
    session_id: str, body: MessageIn, session: SessionDep, user_id: CurrentUserDep,
    agent_client: AgentClientDep, dispatcher: JobDispatcherDep, limits: RateLimitsDep,
    budget: AgentBudgetDep, graphs: AgentGraphsDep, correlation_id: CorrelationIdDep,
    response: Response, idempotency: IdempotencyDep,
) -> PostedOut | Response:
    """A follow-up question in the session: asked in its Conversation (one is
    created on first use), answered from its Findings onwards, and saved into
    it when the run finishes."""
    if agent_client is None:
        raise HTTPException(status_code=503, detail="research is not configured: missing "
                                                    "agent_client")
    if (again := await idempotency.replay(session, body)) is not None:
        return again.response()
    research = ResearchService(session)
    try:
        conversation_id = await research.ensure_conversation(session_id, user_id)
        company_id = (await research.get(session_id, user_id)).company_id
    except RunNotFound as exc:
        raise refused(exc) from exc
    posted: list[Posted] = []

    async def enqueue(job_id: str) -> str:
        result = await ConversationService(session).post(
            conversation_id, user_id, text=body.message, spec=graphs[SUPERVISOR_GRAPH],
            base_budget=budget, correlation_id=correlation_id,
            context=body.context.model_dump(exclude_none=True), api_job_id=job_id,
            spend_cap=limits.spend)
        posted.append(result)
        _audit(session, user_id, "research_session.message_posted", session_id, company_id,
               f"asked: {clip(body.message, 200)}",
               {"agent_run_id": result.run_id, "message_id": result.message_id,
                "conversation_id": conversation_id, "job_id": job_id,
                "question": body.message})
        return result.outbox_id

    def answer(accepted: JobAccepted) -> PostedOut:
        [p] = posted
        return PostedOut(conversation_id=p.conversation_id, message_id=p.message_id,
                         run_id=p.run_id, job_id=accepted.job_id)

    try:
        accepted = await submit_job(
            session, dispatcher, limits, response, user_id=user_id, kind="ask",
            params={"question": body.message, "conversation_id": conversation_id,
                    "research_session_id": session_id},
            correlation_id=correlation_id, enqueue=enqueue, idempotency=idempotency,
            answer=answer)
    except RunRejected as exc:
        raise refused(exc) from exc
    return answer(accepted)


# --------------------------------------------------------------------------
# Saved results
# --------------------------------------------------------------------------


@router.get("/analytics/results/{result_id}", response_model=AnalyticsResultOut)
async def get_analytics_result(result_id: str, session: SessionDep,
                               user_id: CurrentUserDep) -> AnalyticsResultOut:
    try:
        return analytics_out(await ResearchService(session).analytics_result(result_id,
                                                                              user_id))
    except RunNotFound as exc:
        raise refused(exc) from exc


@router.get("/comparisons/results/{result_id}", response_model=ComparisonResultOut)
async def get_comparison_result(result_id: str, session: SessionDep,
                                user_id: CurrentUserDep) -> ComparisonResultOut:
    try:
        return comparison_out(await ResearchService(session).comparison_result(result_id,
                                                                                user_id))
    except RunNotFound as exc:
        raise refused(exc) from exc


# --------------------------------------------------------------------------
# Research reports
# --------------------------------------------------------------------------


@router.post("/research-reports", response_model=ReportAccepted,
             status_code=status.HTTP_202_ACCEPTED)
@audited("research_report.created")
async def generate_report(
    body: ReportIn, session: SessionDep, user_id: CurrentUserDep, agent_client: AgentClientDep,
    dispatcher: JobDispatcherDep, limits: RateLimitsDep, budget: AgentBudgetDep,
    graphs: AgentGraphsDep, correlation_id: CorrelationIdDep, response: Response,
    idempotency: IdempotencyDep,
) -> ReportAccepted | Response:
    """Generate a Research report from one of my sessions: an Agent run of
    the Reporting agent, admitted like `/ask`. Follow it at
    `/api/v1/agent-runs/{run_id}/events`; the report is at
    `/research-reports/{id}` once `ready`."""
    if agent_client is None:
        raise HTTPException(status_code=503, detail="research reports are not configured: "
                                                    "missing agent_client")
    if (again := await idempotency.replay(session, body)) is not None:
        return again.response()
    try:
        research_session = await ResearchService(session).get(body.research_session_id,
                                                               user_id)
    except RunNotFound as exc:
        raise refused(exc) from exc
    company_id, session_title = research_session.company_id, research_session.title
    kind_label = body.kind.value.replace("_", " ")
    made: list[ReportSubmitted] = []

    async def enqueue(job_id: str) -> str:
        submitted = await submit_report(
            session, graphs[RESEARCH_REPORT_GRAPH], user_id=user_id,
            session_id=body.research_session_id, kind=body.kind, title=body.title,
            instructions=body.instructions, base_budget=budget,
            correlation_id=correlation_id, api_job_id=job_id, spend_cap=limits.spend)
        made.append(submitted)
        record_audit(
            session, action="research_report.created", path=AuditPath.RESEARCH,
            subject_type="research_report", subject_id=submitted.report_id,
            company_id=company_id, user_id=user_id, actor_kind=ActorKind.USER,
            summary=f"asked for a {kind_label} report on the Research session {session_title}",
            details={"agent_run_id": submitted.run.run_id, "kind": body.kind.value,
                     "research_session_id": body.research_session_id, "job_id": job_id,
                     "title": body.title},
        )
        return submitted.run.outbox_id

    def answer(accepted: JobAccepted) -> ReportAccepted:
        [m] = made
        return ReportAccepted(research_report_id=m.report_id,
                              research_session_id=body.research_session_id,
                              run_id=m.run.run_id, job_id=accepted.job_id)

    try:
        accepted = await submit_job(
            session, dispatcher, limits, response, user_id=user_id, kind="research_report",
            params={"research_session_id": body.research_session_id, "kind": body.kind.value},
            correlation_id=correlation_id, enqueue=enqueue, idempotency=idempotency,
            answer=answer)
    except RunRejected as exc:
        raise refused(exc) from exc
    return answer(accepted)


@router.get("/research-reports", response_model=ReportListOut)
async def list_reports(session: SessionDep, user_id: CurrentUserDep,
                       research_session_id: Id | None = None,
                       limit: Annotated[int, Query(ge=1, le=200)] = 50) -> ReportListOut:
    rows = await ResearchRepository(session).reports_for_user(
        user_id, session_id=research_session_id, limit=limit)
    return ReportListOut(reports=[await report_out(session, r) for r in rows])


async def _own_report(session: SessionDep, report_id: str, user_id: str) -> ResearchReportRow:
    row = await ResearchRepository(session).report_for_user(report_id, user_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"research report {report_id} not found")
    return row


@router.get("/research-reports/{report_id}", response_model=ReportOut)
async def get_report(report_id: str, session: SessionDep, user_id: CurrentUserDep) -> ReportOut:
    return await report_out(session, await _own_report(session, report_id, user_id))


@router.get("/research-reports/{report_id}/export", response_model=None,
            responses={200: {"model": ExportOut,
                             "description": "A presigned URL, or with `download=true` "
                             "the file itself."}})
async def export_report(
    report_id: str, session: SessionDep, user_id: CurrentUserDep, store: StoreDep,
    format: Literal["markdown", "html"] = "markdown", download: bool = False,
) -> ExportOut | Response:
    """A ready report's Markdown or HTML: a presigned download URL (the
    existing download path), or with `download=true` the file itself."""
    row = await _own_report(session, report_id, user_id)
    key = row.exports.get(format)
    if row.status != "ready" or not key:
        raise HTTPException(status_code=409, detail=f"research report {report_id} is "
                                                    f"{row.status}; nothing to export yet")
    if download:
        data = await store.get_bytes(key)
        ext, media = FORMATS[format]
        return Response(content=data, media_type=media, headers={
            "Content-Disposition": f'attachment; filename="research-report-{report_id}.{ext}"'})
    ttl = get_settings().artifact_url_ttl_seconds
    url = await store.presigned_get_url(key, ttl_seconds=ttl)
    return ExportOut(research_report_id=report_id, format=format, object_key=key, url=url,
                     expires_in=ttl)
