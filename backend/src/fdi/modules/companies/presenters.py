"""Companies' presenters (R11.5): the response bodies in `fdi.modules.companies.schemas`
built from the registry's values (`company_out`, `change_out`, `report_out`), and how
a refused registry change becomes an HTTP error (`refused`). The HTTP glue companies'
and research's routers share (R11.3)."""

from collections.abc import Sequence

from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.modules.companies.schemas import (
    CandidatesOut,
    ChangeOut,
    CinCandidateOut,
    CompanyOut,
    ExistingReportOut,
    ReportOut,
)
from fdi.modules.companies.services.registry import (
    CompanyConflict,
    CompanyCurationError,
    ReportExists,
)
from fdi.modules.companies.services.reports import (
    ChangeView,
    CompanyView,
    ExistingReport,
    ReportView,
)
from fdi.modules.documents import ProcessingOut, ReportStatuses


def _existing_out(r: ExistingReport) -> ExistingReportOut:
    return ExistingReportOut(doc_id=r.doc_id, filename=r.filename, fiscal_year=r.fiscal_year,
                             version=r.version, uploaded_at=r.uploaded_at)


def refused(exc: CompanyCurationError) -> HTTPException:
    if isinstance(exc, ReportExists):
        # The caller asks its Invitee and repeats the request naming this
        # Report in `replaces`: so the problem body carries which one it is.
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail={
            "message": str(exc), "existing_report": _existing_out(exc.existing)})
    if isinstance(exc, CompanyConflict):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc))


def company_out(c: CompanyView) -> CompanyOut:
    return CompanyOut(id=c.id, cin=c.cin, name=c.name, sector=c.sector)


def change_out(c: ChangeView) -> ChangeOut:
    return ChangeOut(
        action=c.action, invitee_id=c.invitee_id, invitee_email=c.invitee_email,
        at=c.at, detail=c.detail,
    )


async def reports_out(
    session: AsyncSession, statuses: ReportStatuses, reports: Sequence[ReportView]
) -> list[ReportOut]:
    """Each Report with what happened to it, for a number of queries that does not depend
    on how many there are. Without one that was deleted since `reports` was read."""
    processing = await statuses.of(session, [r.doc_id for r in reports])
    return [report_out(r, processing[r.doc_id]) for r in reports if r.doc_id in processing]


def report_out(r: ReportView, processing: ProcessingOut) -> ReportOut:
    candidates = r.candidates
    return ReportOut(
        doc_id=r.doc_id, doc_key=r.doc_key, version=r.version, filename=r.filename,
        fiscal_year=r.fiscal_year, fiscal_year_confidence=r.fiscal_year_confidence,
        fiscal_year_reason=r.fiscal_year_reason, fiscal_year_method=r.fiscal_year_method,
        period_start=r.period_start, period_end=r.period_end,
        report_type=r.report_type, company_id=r.company_id,
        link_status=r.link_status, link_method=r.link_method, link_reason=r.link_reason,
        candidates=(
            CandidatesOut(
                cins=[
                    CinCandidateOut(cin=c.cin, name=c.name, page=c.page)
                    for c in candidates.cins
                ],
                names=list(candidates.names),
                companies=[company_out(c) for c in candidates.companies],
            )
            if candidates is not None else None
        ),
        existing_report=(
            _existing_out(r.existing_report) if r.existing_report is not None else None
        ),
        last_change=change_out(r.last_change) if r.last_change is not None else None,
        bases_present=list(r.bases_present), processing_status=r.processing_status,
        processing=processing,
        page_count=r.page_count, uploaded_at=r.uploaded_at, stages_done=r.stages_done,
        stages_total=r.stages_total, failed_stage=r.failed_stage,
    )
