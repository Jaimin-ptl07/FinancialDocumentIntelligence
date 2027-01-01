"""`/api/v1/reports`: one Report's filing, and an Invitee confirming or
correcting it (S2.3).

A Report the issuer stage could not file confidently waits here with its
candidates and the reason. Any Invitee -- no roles -- may file it under a
Company or correct its Company or Fiscal year; every change records who and
when, and re-processing the Report never undoes it. Everything goes through
`fdi.modules.companies.services.registry.CompanyRegistry`, never the tables.

The Report's Financial facts carry its Company and Fiscal year, so either change asks for
them to be stored again, in its own transaction. Nothing else of the Report is reprocessed."""

from fastapi import APIRouter, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.core.logging import get_correlation_id
from fdi.infrastructure.db.engine import SessionDep
from fdi.modules.audit import audited, company_of_report, fiscal_year_of_report, record_audit
from fdi.modules.audit.domain.events import ActorKind, AuditPath
from fdi.modules.companies import (
    ChangeListOut,
    CompanyCurationError,
    CompanyRegistry,
    ReportListOut,
    ReportOut,
    ReportView,
    change_out,
    refused,
    reports_out,
)
from fdi.modules.documents import (
    DispatcherDep,
    ReportStatuses,
    ReportStatusesDep,
    ResolverDep,
    StoreDep,
)
from fdi.modules.facts import request_facts
from fdi.modules.identity import CurrentUserDep
from fdi.modules.research.schemas import CompanyLinkIn, FiscalYearIn

router = APIRouter(prefix="/reports", tags=["reports"])


def _not_found(doc_id: str) -> HTTPException:
    return HTTPException(status_code=404, detail=f"report {doc_id} not found")


async def _out(
    session: AsyncSession, statuses: ReportStatuses, report: ReportView
) -> ReportOut:
    shown = await reports_out(session, statuses, [report])
    if not shown:  # deleted since it was read
        raise _not_found(report.doc_id)
    return shown[0]


@router.get("/awaiting-confirmation", response_model=ReportListOut)
async def reports_awaiting_confirmation(
    session: SessionDep, store: StoreDep, statuses: ReportStatusesDep
) -> ReportListOut:
    """Every Report waiting for an Invitee, newest upload first."""
    reports = await CompanyRegistry(session, store).reports_awaiting_confirmation()
    return ReportListOut(reports=await reports_out(session, statuses, reports))


@router.get("/{doc_id}", response_model=ReportOut)
async def get_report(
    doc_id: str, session: SessionDep, store: StoreDep, statuses: ReportStatusesDep
) -> ReportOut:
    report = await CompanyRegistry(session, store).report(doc_id)
    if report is None:
        raise _not_found(doc_id)
    return await _out(session, statuses, report)


@router.put("/{doc_id}/company", response_model=ReportOut)
@audited("report.link_confirmed", "report.link_corrected")
async def link_report(
    doc_id: str, body: CompanyLinkIn, session: SessionDep, store: StoreDep,
    invitee_id: CurrentUserDep, resolver: ResolverDep, dispatcher: DispatcherDep,
    statuses: ReportStatusesDep,
) -> ReportOut:
    """Confirm the Report's Company, or correct it to another. 409 when that
    Company already has a Report for its Fiscal year and `replaces` does not
    name it (the problem's `existing_report` says which); 422 when the Company
    does not exist."""
    previous = await company_of_report(session, doc_id)
    try:
        report = await CompanyRegistry(session, store).link_report(
            doc_id, company_id=body.company_id, invitee_id=invitee_id, replaces=body.replaces
        )
    except CompanyCurationError as exc:
        raise refused(exc) from exc
    if report is None:
        raise _not_found(doc_id)
    corrected = previous is not None and previous != body.company_id
    record_audit(
        session, action="report.link_corrected" if corrected else "report.link_confirmed",
        path=AuditPath.FILINGS, subject_type="report", subject_id=doc_id,
        company_id=body.company_id, user_id=invitee_id, actor_kind=ActorKind.USER,
        summary=(f"{'corrected' if corrected else 'confirmed'} the Company of Report "
                 f"{report.filename or doc_id}"),
        details={"company_id": [previous, body.company_id] if corrected else body.company_id}
        | ({"replaces": body.replaces} if body.replaces else {}),
    )
    await request_facts(session, resolver, doc_id=doc_id, requested_by=invitee_id,
                        correlation_id=get_correlation_id() or "")
    await session.commit()
    await dispatcher.flush()
    return await _out(session, statuses, report)


@router.put("/{doc_id}/fiscal-year", response_model=ReportOut)
@audited("report.fiscal_year_corrected")
async def correct_fiscal_year(
    doc_id: str, body: FiscalYearIn, session: SessionDep, store: StoreDep,
    invitee_id: CurrentUserDep, resolver: ResolverDep, dispatcher: DispatcherDep,
    statuses: ReportStatusesDep,
) -> ReportOut:
    """Correct the Report's Fiscal year; its period and its place in its
    Company's history follow. 409 when another Report holds that year and
    `replaces` does not name it; 422 for a label that is not one Fiscal year."""
    before = await fiscal_year_of_report(session, doc_id)
    try:
        report = await CompanyRegistry(session, store).correct_fiscal_year(
            doc_id, fiscal_year=body.fiscal_year, invitee_id=invitee_id, replaces=body.replaces
        )
    except CompanyCurationError as exc:
        raise refused(exc) from exc
    if report is None:
        raise _not_found(doc_id)
    record_audit(
        session, action="report.fiscal_year_corrected", path=AuditPath.FILINGS,
        subject_type="report", subject_id=doc_id, company_id=report.company_id,
        user_id=invitee_id, actor_kind=ActorKind.USER,
        summary=(f"set the Fiscal year of Report {report.filename or doc_id} to "
                 f"{report.fiscal_year}"),
        details={"fiscal_year": [before, report.fiscal_year]}
        | ({"replaces": body.replaces} if body.replaces else {}),
    )
    await request_facts(session, resolver, doc_id=doc_id, requested_by=invitee_id,
                        correlation_id=get_correlation_id() or "")
    await session.commit()
    await dispatcher.flush()
    return await _out(session, statuses, report)


@router.get("/{doc_id}/changes", response_model=ChangeListOut)
async def report_changes(doc_id: str, session: SessionDep, store: StoreDep) -> ChangeListOut:
    """Every manual change to the Report's Company or Fiscal year -- who made
    it and when, oldest first."""
    registry = CompanyRegistry(session, store)
    if await registry.report(doc_id) is None:
        raise _not_found(doc_id)
    return ChangeListOut(changes=[change_out(c) for c in await registry.report_changes(doc_id)])
