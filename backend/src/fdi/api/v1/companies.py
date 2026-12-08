"""`/api/v1/companies`: the Company registry as Invitees see it.

Every Invitee sees every Company and every Report filed under it -- these
are Public filings, so there is no per-user filtering here and none may be
added through Workspaces (#16). All reads go through
`fdi.pipeline.companies.CompanyRegistry`, never the tables.

UX2 (#83): a Company is also where Reports are uploaded (`POST
/{company_id}/reports`, wrapping the one intake path) and deleted."""

from datetime import date, datetime
from typing import Literal

import structlog
from fastapi import APIRouter, File, Form, HTTPException, Response, UploadFile, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.api import limits as ratelimit
from fdi.api.companies_deps import EraseServicesDep
from fdi.api.documents_deps import StoreDep
from fdi.api.jobs_deps import DispatcherDep, RateLimitsDep
from fdi.infrastructure.db.engine import SessionDep, SessionFactoryDep
from fdi.modules.audit.dependencies import audited
from fdi.modules.audit.domain.events import ActorKind, AuditPath
from fdi.modules.audit.repositories.events import record_audit
from fdi.modules.identity import CurrentUserDep
from fdi.observability.correlation import CorrelationIdDep
from fdi.pipeline.companies import (
    REPORT_TYPE_ANNUAL,
    UNSET,
    ChangeView,
    CompanyConflict,
    CompanyCurationError,
    CompanyRegistry,
    CompanySummary,
    CompanyView,
    IdentifierView,
    ReportView,
    UnknownCompany,
)
from fdi.pipeline.filings import (
    FiledElsewhere,
    after_erase,
    erase_report,
    upload_into_company,
)
from fdi.platform.config import get_settings
from fdi.platform.db.models import Document
from fdi.platform.db.repository import DocumentRepository

router = APIRouter(prefix="/companies", tags=["companies"])
log = structlog.get_logger(__name__)


class CompanyOut(BaseModel):
    id: str
    cin: str
    name: str
    # Free text an Invitee entered (UX2); None until one does.
    sector: str | None = None


class CompanySummaryOut(CompanyOut):
    """A Company as the Companies list shows it (UX2, #83)."""

    # Reports in its history, each Fiscal year once.
    report_count: int
    latest_fiscal_year: str | None
    # The latest of: its creation, a Report uploaded under it, an Audit
    # event naming it.
    last_activity_at: datetime | None


class CompanyListOut(BaseModel):
    companies: list[CompanySummaryOut]


class ChangeOut(BaseModel):
    action: str
    invitee_id: str
    invitee_email: str
    at: datetime
    detail: dict[str, object]


class CinCandidateOut(BaseModel):
    cin: str
    name: str | None
    page: int | None


class CandidatesOut(BaseModel):
    """What an Invitee chooses between for a Report awaiting confirmation."""

    cins: list[CinCandidateOut]
    names: list[str]
    companies: list[CompanyOut]


class ReportOut(BaseModel):
    doc_id: str
    doc_key: str | None
    version: int | None
    filename: str | None
    fiscal_year: str | None
    fiscal_year_confidence: str | None
    fiscal_year_reason: str | None
    # None (read by the issuer stage) or "confirmed_by_invitee".
    fiscal_year_method: str | None
    period_start: date | None
    period_end: date | None
    report_type: str | None
    company_id: str | None
    link_status: str | None
    link_method: str | None
    # Why the issuer stage could or could not file it (None once an Invitee
    # has); `candidates` only while awaiting confirmation.
    link_reason: str | None
    candidates: CandidatesOut | None
    # The latest manual change to its Company or Fiscal year: who and when.
    last_change: ChangeOut | None
    bases_present: list[str]
    processing_status: str
    # Pages as OCR read them; None before OCR has run.
    page_count: int | None = None
    # UX2 (#83): when it was uploaded, and how far ingestion has got.
    uploaded_at: datetime | None = None
    stages_done: int = 0
    stages_total: int = 0
    failed_stage: str | None = None


class ReportListOut(BaseModel):
    """Newest Fiscal year first."""

    reports: list[ReportOut]


def _company_out(c: CompanyView) -> CompanyOut:
    return CompanyOut(id=c.id, cin=c.cin, name=c.name, sector=c.sector)


def _summary_out(s: CompanySummary) -> CompanySummaryOut:
    c = s.company
    return CompanySummaryOut(
        id=c.id, cin=c.cin, name=c.name, sector=c.sector, report_count=s.report_count,
        latest_fiscal_year=s.latest_fiscal_year, last_activity_at=s.last_activity_at,
    )


def change_out(c: ChangeView) -> ChangeOut:
    return ChangeOut(
        action=c.action, invitee_id=c.invitee_id, invitee_email=c.invitee_email,
        at=c.at, detail=c.detail,
    )


def report_out(r: ReportView) -> ReportOut:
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
                companies=[_company_out(c) for c in candidates.companies],
            )
            if candidates is not None else None
        ),
        last_change=change_out(r.last_change) if r.last_change is not None else None,
        bases_present=list(r.bases_present), processing_status=r.processing_status,
        page_count=r.page_count, uploaded_at=r.uploaded_at, stages_done=r.stages_done,
        stages_total=r.stages_total, failed_stage=r.failed_stage,
    )


@router.get("", response_model=CompanyListOut)
async def list_companies(
    session: SessionDep, store: StoreDep, q: str | None = None
) -> CompanyListOut:
    """Every Company, or with `q` those found by name, alias, exchange
    identifier or CIN ("RIL", "Reliance Industries Ltd."); each with its
    Report count, newest Fiscal year and last activity (one query for all)."""
    registry = CompanyRegistry(session, store)
    companies = (
        await registry.search(q) if q is not None and q.strip()
        else await registry.list_companies()
    )
    return CompanyListOut(
        companies=[_summary_out(s) for s in await registry.summarise(companies)]
    )


# --- hand curation (S2.4): any Invitee; every change is logged with who/when --

IdentifierType = Literal["nse_symbol", "bse_code", "isin", "alias"]


class CompanyIn(BaseModel):
    name: str
    cin: str
    sector: str | None = None
    # Added as `alias` identifiers in the same transaction (UX2).
    aliases: list[str] = Field(default_factory=list, max_length=20)


class CompanyPatch(BaseModel):
    name: str | None = None
    cin: str | None = None
    # Sent as null, clears the sector; left out, leaves it.
    sector: str | None = None


class IdentifierIn(BaseModel):
    type: IdentifierType
    value: str


class IdentifierOut(BaseModel):
    id: str
    type: str
    value: str


class IdentifierListOut(BaseModel):
    identifiers: list[IdentifierOut]


class ChangeListOut(BaseModel):
    changes: list[ChangeOut]


def _identifier_out(i: IdentifierView) -> IdentifierOut:
    return IdentifierOut(id=i.id, type=i.kind, value=i.value)


def refused(exc: CompanyCurationError) -> HTTPException:
    if isinstance(exc, CompanyConflict):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc))


def _not_found(company_id: str) -> HTTPException:
    return HTTPException(status_code=404, detail=f"company {company_id} not found")


@router.post("", response_model=CompanyOut, status_code=status.HTTP_201_CREATED)
@audited("company.created")
async def create_company(
    body: CompanyIn, session: SessionDep, store: StoreDep, invitee_id: CurrentUserDep
) -> CompanyOut:
    """Add a Company by hand, with its sector and aliases. A Report ingested
    later that prints this CIN is filed under it. 409 when the CIN or an
    alias already belongs to a Company (and nothing is created)."""
    try:
        company = await CompanyRegistry(session, store).create_company(
            name=body.name, cin=body.cin, invitee_id=invitee_id, sector=body.sector,
            aliases=tuple(body.aliases),
        )
    except CompanyCurationError as exc:
        raise refused(exc) from exc
    details: dict[str, object] = {"name": company.name, "cin": company.cin}
    if company.sector is not None:
        details["sector"] = company.sector
    if body.aliases:
        details["aliases"] = list(body.aliases)
    record_audit(
        session, action="company.created", path=AuditPath.FILINGS, subject_type="company",
        subject_id=company.id, company_id=company.id, user_id=invitee_id,
        actor_kind=ActorKind.USER, summary=f"created Company {company.name}",
        details=details,
    )
    await session.commit()
    return _company_out(company)


@router.patch("/{company_id}", response_model=CompanyOut)
@audited("company.updated")
async def update_company(
    company_id: str, body: CompanyPatch, session: SessionDep, store: StoreDep,
    invitee_id: CurrentUserDep,
) -> CompanyOut:
    try:
        company = await CompanyRegistry(session, store).update_company(
            company_id, invitee_id=invitee_id, name=body.name, cin=body.cin,
            sector=body.sector if "sector" in body.model_fields_set else UNSET,
        )
    except CompanyCurationError as exc:
        raise refused(exc) from exc
    if company is None:
        raise _not_found(company_id)
    record_audit(
        session, action="company.updated", path=AuditPath.FILINGS, subject_type="company",
        subject_id=company.id, company_id=company.id, user_id=invitee_id,
        actor_kind=ActorKind.USER, summary=f"updated Company {company.name}",
        details=body.model_dump(exclude_unset=True),
    )
    await session.commit()
    return _company_out(company)


@router.get("/{company_id}/identifiers", response_model=IdentifierListOut)
async def list_identifiers(
    company_id: str, session: SessionDep, store: StoreDep
) -> IdentifierListOut:
    registry = CompanyRegistry(session, store)
    if await registry.get_company(company_id) is None:
        raise _not_found(company_id)
    identifiers = await registry.identifiers(company_id)
    return IdentifierListOut(identifiers=[_identifier_out(i) for i in identifiers])


@router.post(
    "/{company_id}/identifiers",
    response_model=IdentifierOut,
    status_code=status.HTTP_201_CREATED,
)
@audited("company.identifier_added")
async def add_identifier(
    company_id: str, body: IdentifierIn, session: SessionDep, store: StoreDep,
    invitee_id: CurrentUserDep,
) -> IdentifierOut:
    """Add an NSE symbol, BSE code, ISIN or alias. 409 when any Company
    already has that (type, value)."""
    try:
        identifier = await CompanyRegistry(session, store).add_identifier(
            company_id, kind=body.type, value=body.value, invitee_id=invitee_id
        )
    except CompanyCurationError as exc:
        raise refused(exc) from exc
    if identifier is None:
        raise _not_found(company_id)
    record_audit(
        session, action="company.identifier_added", path=AuditPath.FILINGS,
        subject_type="company", subject_id=company_id, company_id=company_id,
        user_id=invitee_id, actor_kind=ActorKind.USER,
        summary=f"added the {identifier.kind} {identifier.value} to a Company",
        details={"identifier_id": identifier.id, "type": identifier.kind,
                 "value": identifier.value},
    )
    await session.commit()
    return _identifier_out(identifier)


@router.delete(
    "/{company_id}/identifiers/{identifier_id}", status_code=status.HTTP_204_NO_CONTENT
)
@audited("company.identifier_removed")
async def remove_identifier(
    company_id: str, identifier_id: str, session: SessionDep, store: StoreDep,
    invitee_id: CurrentUserDep,
) -> Response:
    registry = CompanyRegistry(session, store)
    gone = next((i for i in await registry.identifiers(company_id) if i.id == identifier_id),
                None)
    removed = await registry.remove_identifier(
        company_id, identifier_id, invitee_id=invitee_id
    )
    if not removed:
        raise HTTPException(
            status_code=404,
            detail=f"company {company_id} has no identifier {identifier_id}",
        )
    record_audit(
        session, action="company.identifier_removed", path=AuditPath.FILINGS,
        subject_type="company", subject_id=company_id, company_id=company_id,
        user_id=invitee_id, actor_kind=ActorKind.USER,
        summary=(f"removed the {gone.kind} {gone.value} from a Company" if gone
                 else "removed an identifier from a Company"),
        details={"identifier_id": identifier_id}
        | ({"type": gone.kind, "value": gone.value} if gone else {}),
    )
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/{company_id}/changes", response_model=ChangeListOut)
async def list_changes(company_id: str, session: SessionDep, store: StoreDep) -> ChangeListOut:
    """Every manual change to the Company -- who made it and when."""
    registry = CompanyRegistry(session, store)
    if await registry.get_company(company_id) is None:
        raise _not_found(company_id)
    return ChangeListOut(changes=[change_out(c) for c in await registry.changes(company_id)])


@router.get("/{company_id}", response_model=CompanyOut)
async def get_company(company_id: str, session: SessionDep, store: StoreDep) -> CompanyOut:
    company = await CompanyRegistry(session, store).get_company(company_id)
    if company is None:
        raise HTTPException(status_code=404, detail=f"company {company_id} not found")
    return _company_out(company)


@router.get("/{company_id}/reports", response_model=ReportListOut)
async def company_reports(
    company_id: str, session: SessionDep, store: StoreDep
) -> ReportListOut:
    registry = CompanyRegistry(session, store)
    if await registry.get_company(company_id) is None:
        raise HTTPException(status_code=404, detail=f"company {company_id} not found")
    reports = await registry.company_reports(company_id)
    return ReportListOut(reports=[report_out(r) for r in reports])


# --- filings inside a Company (UX2, #83) -------------------------------------


class CompanyUploadOut(BaseModel):
    """The Report an upload into a Company made (or found)."""

    report: ReportOut
    # False when these bytes were already this Company's Report (200).
    created: bool
    # Whether its reading was queued; False when nothing new was uploaded,
    # or the broker refused (re-run it from the Report's stages).
    ingestion_started: bool


def _upload_refused(exc: CompanyCurationError | FiledElsewhere) -> HTTPException:
    if isinstance(exc, UnknownCompany):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, FiledElsewhere):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    return refused(exc)


@router.post(
    "/{company_id}/reports",
    response_model=CompanyUploadOut,
    status_code=status.HTTP_201_CREATED,
)
@audited("report.uploaded")
async def upload_report(
    company_id: str,
    session: SessionDep,
    session_factory: SessionFactoryDep,
    store: StoreDep,
    limits: RateLimitsDep,
    dispatcher: DispatcherDep,
    correlation_id: CorrelationIdDep,
    response: Response,
    invitee_id: CurrentUserDep,
    file: UploadFile = File(...),
    fiscal_year: str | None = Form(default=None),
    report_type: str = Form(default=REPORT_TYPE_ANNUAL),
    replaces: str | None = Form(default=None),
) -> CompanyUploadOut:
    """Upload an annual report PDF into this Company and start reading it.

    It wraps the same intake as `POST /documents` (dedup by checksum, next
    version of a key) and files the Report under this Company as the
    Invitee's assertion. Uploading for the same Fiscal year and report type
    -- or naming the Report it `replaces` -- adds the next version of that
    Report (S2.6). Once read, a Report printing another Company's CIN awaits
    confirmation here rather than being re-filed.

    201 with the new Report; 200 when the same bytes were already this
    Company's Report; 404 no such Company; 409 the bytes are a Report filed
    elsewhere; 413 too large; 415 not a PDF; 422 a malformed Fiscal year,
    report type or `replaces`."""
    if file.content_type != "application/pdf":
        raise HTTPException(status_code=415, detail="only application/pdf is accepted")
    data = await file.read()
    cap_mb = get_settings().max_upload_mb
    if len(data) > cap_mb * 1024 * 1024:
        raise HTTPException(status_code=413, detail=f"file exceeds {cap_mb} MB")
    fy = fiscal_year.strip() if fiscal_year and fiscal_year.strip() else None
    # Metered only once the upload is acceptable: a 415/413 costs nothing.
    quota = await ratelimit.admit_upload(limits, invitee_id)

    async def audit(s: AsyncSession, doc: Document) -> None:
        record_audit(
            s, action="report.uploaded", path=AuditPath.FILINGS, subject_type="report",
            subject_id=doc.id, company_id=company_id, user_id=invitee_id,
            actor_kind=ActorKind.USER,
            summary=(f"uploaded {doc.filename} into a Company as version {doc.version} "
                     f"of {doc.doc_key}"),
            details={"filename": doc.filename, "doc_key": doc.doc_key, "version": doc.version,
                     "byte_size": doc.byte_size, "checksum": doc.checksum,
                     "fiscal_year": fy, "report_type": report_type,
                     "replaces": replaces},
        )

    try:
        upload = await upload_into_company(
            pdf=data, filename=file.filename or "upload.pdf", company_id=company_id,
            invitee_id=invitee_id, fiscal_year=fy, report_type=report_type,
            replaces=replaces or None, session_factory=session_factory, store=store,
            on_created=audit,
        )
    except (CompanyCurationError, FiledElsewhere) as exc:
        await ratelimit.refund(limits, ratelimit.UPLOADS, invitee_id)
        raise _upload_refused(exc) from exc
    except Exception:
        await ratelimit.refund(limits, ratelimit.UPLOADS, invitee_id)
        raise
    ratelimit.set_quota_headers(response, quota)

    started = False
    if upload.created:
        try:
            dispatcher.dispatch(upload.doc.id, "ocr", correlation_id)
            started = True
        except Exception as exc:  # noqa: BLE001 -- the Report is stored either way
            log.warning("filings.ingest_dispatch_failed", doc_id=upload.doc.id, error=repr(exc))
    else:
        response.status_code = status.HTTP_200_OK
    report = await CompanyRegistry(session, store).report(upload.doc.id)
    if report is None:  # deleted between the upload and this read
        raise HTTPException(status_code=404, detail=f"report {upload.doc.id} not found")
    return CompanyUploadOut(
        report=report_out(report), created=upload.created, ingestion_started=started
    )


@router.delete("/{company_id}/reports/{doc_id}", status_code=status.HTTP_204_NO_CONTENT)
@audited("report.deleted")
async def delete_report(
    company_id: str,
    doc_id: str,
    session: SessionDep,
    store: StoreDep,
    erase_services: EraseServicesDep,
    invitee_id: CurrentUserDep,
) -> Response:
    """Delete one version of a Report filed under this Company, from every
    store it left data in; its Company's Financial facts are re-derived from
    what remains. 404 when the Report is not this Company's."""
    doc = await DocumentRepository(session).get(doc_id)
    if doc is None or doc.company_id != company_id:
        raise HTTPException(
            status_code=404, detail=f"company {company_id} has no report {doc_id}"
        )
    filename, doc_key, version, fiscal_year = (
        doc.filename, doc.doc_key, doc.version, doc.fiscal_year)
    await erase_report(session, doc=doc, store=store, services=erase_services)
    record_audit(
        session, action="report.deleted", path=AuditPath.FILINGS, subject_type="report",
        subject_id=doc_id, company_id=company_id, user_id=invitee_id,
        actor_kind=ActorKind.USER,
        summary=f"deleted {filename or doc_id} (version {version} of {doc_key})",
        details={"filename": filename, "doc_key": doc_key, "version": version,
                 "fiscal_year": fiscal_year},
    )
    await session.commit()
    await after_erase(session, doc_id=doc_id, store=store, company_id=company_id,
                      services=erase_services)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
