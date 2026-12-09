"""Research's presenters (R11.5): the response views built from its rows and the
agent runtime's Conversation rows, and how a refused run or session becomes an HTTP
error. Cut out of the research and conversations routers in Task 17 (the two
routers' identical `_refused` became one `refused`)."""

from fastapi import HTTPException

from fdi.infrastructure.db.engine import SessionDep
from fdi.modules.agents import AgentRunRepository, RunNotFound
from fdi.modules.agents.domain.runtime import RunStatus
from fdi.modules.agents.models import ConversationMessageRow, ConversationRow
from fdi.modules.research.models import (
    AnalyticsResultRow,
    ComparisonResultRow,
    EvidenceSnapshotRow,
    ResearchFindingRow,
    ResearchReportRow,
    ResearchSessionRow,
)
from fdi.modules.research.schemas import (
    AnalyticsResultOut,
    ComparisonResultOut,
    ConversationOut,
    FindingOut,
    MessageOut,
    ReportOut,
    SessionOut,
    SnapshotOut,
)

# --------------------------------------------------------------------------
# Mapping
# --------------------------------------------------------------------------


def refused(exc: Exception) -> HTTPException:
    if isinstance(exc, RunNotFound):
        return HTTPException(status_code=404, detail=str(exc))
    return HTTPException(status_code=422, detail=str(exc))


def session_out(r: ResearchSessionRow) -> SessionOut:
    return SessionOut(research_session_id=r.id, title=r.title, description=r.description,
                      status=r.status, company_id=r.company_id,
                      conversation_id=r.conversation_id, created_at=r.created_at,
                      updated_at=r.updated_at)


def finding_out(f: ResearchFindingRow) -> FindingOut:
    return FindingOut(finding_id=f.id, research_session_id=f.session_id, run_id=f.run_id,
                      title=f.title, description=f.description, type=f.type, status=f.status,
                      claims=list(f.claims), concepts=list(f.concepts),
                      fiscal_years=list(f.fiscal_years), evidence_ids=list(f.evidence_ids),
                      created_at=f.created_at)


def snapshot_out(s: EvidenceSnapshotRow) -> SnapshotOut:
    return SnapshotOut(evidence_id=s.evidence_id, kind=s.kind, found=s.found, doc_id=s.doc_id,
                       doc_key=s.doc_key, report_version=s.report_version,
                       company_id=s.company_id, fiscal_year=s.fiscal_year, page=s.page,
                       section=s.section, basis=s.basis, location=dict(s.location),
                       content=s.content, created_at=s.created_at)


def analytics_out(a: AnalyticsResultRow) -> AnalyticsResultOut:
    return AnalyticsResultOut(
        analytics_result_id=a.id, research_session_id=a.session_id, run_id=a.run_id,
        metric=a.metric, company_id=a.company_id, fiscal_year=a.fiscal_year, basis=a.basis,
        status=a.status, value=a.value, unit=a.unit, formula=a.formula,
        inputs=list(a.inputs), reasons=list(a.reasons), warnings=list(a.warnings),
        created_at=a.created_at)


def comparison_out(c: ComparisonResultRow) -> ComparisonResultOut:
    return ComparisonResultOut(
        comparison_result_id=c.id, research_session_id=c.session_id, run_id=c.run_id,
        mode=c.mode, measure_kind=c.measure_kind, measure=c.measure, comparable=c.comparable,
        subjects=list(c.subjects), values=list(c.values), verdicts=list(c.verdicts),
        reasons=list(c.reasons), created_at=c.created_at)


async def report_out(session: SessionDep, r: ResearchReportRow) -> ReportOut:
    """A report still `generating` whose run ended without saving one is
    shown `failed`, with the run's reason."""
    state, error = r.status, r.error
    if state == "generating" and r.run_id:
        run = await AgentRunRepository(session).get(r.run_id)
        if run is not None and run.status in (RunStatus.FAILED.value,
                                              RunStatus.CANCELLED.value):
            state, error = "failed", run.error or f"the run was {run.status}"
    return ReportOut(research_report_id=r.id, research_session_id=r.session_id,
                     run_id=r.run_id, kind=r.kind, title=r.title, instructions=r.instructions,
                     status=state, error=error, body=r.body if state == "ready" else None,
                     formats=sorted(r.exports), created_at=r.created_at,
                     updated_at=r.updated_at)


def conversation_out(c: ConversationRow) -> ConversationOut:
    ids = list(c.company_ids or ([c.company_id] if c.company_id else []))
    return ConversationOut(conversation_id=c.id, title=c.title, company_id=c.company_id,
                           company_ids=ids, messages=c.last_seq,
                           created_at=c.created_at, updated_at=c.updated_at)


def message_out(m: ConversationMessageRow, run_status: str | None) -> MessageOut:
    return MessageOut(
        message_id=m.id, seq=m.seq, role=m.role, kind=m.kind, text=m.text, run_id=m.run_id,
        run_status=run_status, claims=list(m.claims or []), not_verified=list(m.not_verified or []),
        citations=list(m.citations or []), scope=m.scope, created_at=m.created_at,
    )
