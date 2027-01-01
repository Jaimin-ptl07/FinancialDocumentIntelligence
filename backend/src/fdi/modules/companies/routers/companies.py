"""`/api/v1/companies`: the Company registry as Invitees see it.

Every Invitee sees every Company and every Report filed under it -- these
are Public filings, so there is no per-user filtering here and none may be
added through Workspaces (#16). All reads go through
`fdi.modules.companies.services.registry.CompanyRegistry`, never the tables.

UX2 (#83): a Company is also where Reports are uploaded (`POST
/{company_id}/reports`, wrapping the one intake path) and deleted."""

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, File, Form, HTTPException, Response, UploadFile, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.core.config import get_settings
from fdi.infrastructure.db.engine import SessionDep, SessionFactoryDep
from fdi.modules.audit import audited, record_audit
from fdi.modules.audit.domain.events import ActorKind, AuditPath
from fdi.modules.companies.dependencies import BatchUploadDep, EraseServicesDep
from fdi.modules.companies.presenters import (
    change_out,
    company_out,
    refused,
    reports_out,
)
from fdi.modules.companies.schemas import (
    ChangeListOut,
    CompanyOut,
    ReportListOut,
    ReportOut,
)
from fdi.modules.companies.services.filings import (
    FiledElsewhere,
    after_erase,
    erase_report,
    upload_into_company,
)
from fdi.modules.companies.services.registry import (
    UNSET,
    CompanyCurationError,
    CompanyRegistry,
    UnknownCompany,
)
from fdi.modules.companies.services.reports import (
    REPORT_TYPE_ANNUAL,
    CompanySummary,
    IdentifierView,
)
from fdi.modules.documents import (
    BatchRefused,
    DagResolver,
    DispatcherDep,
    DocumentRepository,
    ReportStatusesDep,
    ResolverDep,
    StoreDep,
    add_reports,
    add_upload_to_batch,
    request_processing,
)
from fdi.modules.documents.models import Document
from fdi.modules.identity import CurrentUserDep
from fdi.modules.jobs import (
    UPLOADS,
    RateLimitsDep,
    admit_upload,
    refund,
    set_quota_headers,
)
from fdi.observability.correlation import CorrelationIdDep

router = APIRouter(prefix="/companies", tags=["companies"])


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


def _summary_out(s: CompanySummary) -> CompanySummaryOut:
    c = s.company
    return CompanySummaryOut(
        id=c.id, cin=c.cin, name=c.name, sector=c.sector, report_count=s.report_count,
        latest_fiscal_year=s.latest_fiscal_year, last_activity_at=s.last_activity_at,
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


def _identifier_out(i: IdentifierView) -> IdentifierOut:
    return IdentifierOut(id=i.id, type=i.kind, value=i.value)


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
    return company_out(company)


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
    return company_out(company)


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
    return company_out(company)


@router.get("/{company_id}/reports", response_model=ReportListOut)
async def company_reports(
    company_id: str, session: SessionDep, store: StoreDep, statuses: ReportStatusesDep
) -> ReportListOut:
    registry = CompanyRegistry(session, store)
    if await registry.get_company(company_id) is None:
        raise HTTPException(status_code=404, detail=f"company {company_id} not found")
    reports = await registry.company_reports(company_id)
    return ReportListOut(reports=await reports_out(session, statuses, reports))


# --- filings inside a Company (UX2, #83) -------------------------------------


class CompanyUploadOut(BaseModel):
    """The Report an upload into a Company made (or found)."""

    report: ReportOut
    # False when these bytes were already this Company's Report (200).
    created: bool
    # Whether it is read now. False when nothing new was uploaded, or while its Batch has
    # not started or is paused.
    ingestion_started: bool
    # Why a Report FDI held already was not added to the Batch `batch_id` names.
    batch_refused: str | None = None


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
@audited("report.uploaded", "batch.reports_added")
async def upload_report(
    company_id: str,
    session: SessionDep,
    session_factory: SessionFactoryDep,
    store: StoreDep,
    limits: RateLimitsDep,
    resolver: ResolverDep,
    dispatcher: DispatcherDep,
    statuses: ReportStatusesDep,
    correlation_id: CorrelationIdDep,
    response: Response,
    invitee_id: CurrentUserDep,
    batch_id: BatchUploadDep,
    file: UploadFile = File(...),
    fiscal_year: str | None = Form(default=None),
    report_type: str = Form(default=REPORT_TYPE_ANNUAL),
    replaces: str | None = Form(default=None),
) -> CompanyUploadOut:
    """Upload an annual report PDF into this Company and start reading it.

    It wraps the same intake as `POST /documents` (dedup by checksum, next
    version of a key) and files the Report under this Company as the
    Invitee's assertion. Naming the Report it `replaces` adds the next version
    of that Report (S2.6). Stating a Fiscal year that already has a Report,
    without naming it, is refused with that Report in `existing_report`: ask,
    then send it again with `replaces`. Once read, a Report printing another
    Company's CIN, or a Fiscal year another Report holds, awaits confirmation
    here rather than being re-filed or replacing it.

    With `batch_id`, which is for admins, it is read when that Batch runs, and does not
    count against the daily upload limit. If FDI holds these bytes already, that Report is
    added to the Batch as `POST /batches/{id}/reports` does it, or `batch_refused` says why
    not.

    201 with the new Report; 200 when the same bytes were already this
    Company's Report; 404 no such Company; 409 the bytes are a Report filed
    elsewhere, or the Fiscal year already has a Report; 413 too large; 415 not
    a PDF; 422 a malformed Fiscal year, report type or `replaces`."""
    if file.content_type != "application/pdf":
        raise HTTPException(status_code=415, detail="only application/pdf is accepted")
    data = await file.read()
    cap_mb = get_settings().max_upload_mb
    if len(data) > cap_mb * 1024 * 1024:
        raise HTTPException(status_code=413, detail=f"file exceeds {cap_mb} MB")
    fy = fiscal_year.strip() if fiscal_year and fiscal_year.strip() else None
    # Metered only once the upload is acceptable: a 415/413 costs nothing.
    quota = await admit_upload(limits, invitee_id) if batch_id is None else None

    async def give_back() -> None:
        if quota is not None:
            await refund(limits, UPLOADS, invitee_id, window_start=quota.window_start)

    started = False

    async def record_and_request(s: AsyncSession, doc: Document) -> None:
        nonlocal started
        record_audit(
            s, action="report.uploaded", path=AuditPath.FILINGS, subject_type="report",
            subject_id=doc.id, company_id=company_id, user_id=invitee_id,
            actor_kind=ActorKind.USER,
            summary=(f"uploaded {doc.filename} into a Company as version {doc.version} "
                     f"of {doc.doc_key}"),
            details={"filename": doc.filename, "doc_key": doc.doc_key, "version": doc.version,
                     "byte_size": doc.byte_size, "checksum": doc.checksum,
                     "fiscal_year": fy, "report_type": report_type,
                     "replaces": replaces} | ({"batch_id": batch_id} if batch_id else {}),
        )
        # Commits with the Report: none is stored that nobody will read.
        if batch_id is not None:
            started = await add_upload_to_batch(
                s, resolver, batch_id, doc_id=doc.id, requested_by=invitee_id,
                correlation_id=correlation_id)
        else:
            await request_processing(s, resolver, doc_id=doc.id, from_stage="ocr",
                                     requested_by=invitee_id, correlation_id=correlation_id)
            started = True

    try:
        upload = await upload_into_company(
            pdf=data, filename=file.filename or "upload.pdf", company_id=company_id,
            invitee_id=invitee_id, fiscal_year=fy, report_type=report_type,
            replaces=replaces or None, session_factory=session_factory, store=store,
            on_created=record_and_request,
        )
    except (CompanyCurationError, FiledElsewhere) as exc:
        await give_back()
        raise _upload_refused(exc) from exc
    except BatchRefused as exc:  # it finished since `BatchUploadDep` asked
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception:
        await give_back()
        raise
    if quota is not None:
        set_quota_headers(response, quota)

    not_added = None
    if not upload.created:
        response.status_code = status.HTTP_200_OK
        if batch_id is not None:
            started, not_added = await _add_to_batch(
                session, resolver, batch_id, upload.doc.id, company_id=company_id,
                user_id=invitee_id, correlation_id=correlation_id)
    if started or upload.created:
        await dispatcher.flush()
    report = await CompanyRegistry(session, store).report(upload.doc.id)
    shown = await reports_out(session, statuses, [report] if report is not None else [])
    if not shown:  # deleted between the upload and this read
        raise HTTPException(status_code=404, detail=f"report {upload.doc.id} not found")
    return CompanyUploadOut(
        report=shown[0], created=upload.created, ingestion_started=started,
        batch_refused=not_added,
    )


async def _add_to_batch(
    s: AsyncSession, resolver: DagResolver, batch_id: str, doc_id: str, *, company_id: str,
    user_id: str, correlation_id: str,
) -> tuple[bool, str | None]:
    """Add a Report FDI held already. Whether it is processed now, and why it was not added."""
    try:
        added = await add_reports(s, resolver, batch_id, [doc_id], requested_by=user_id,
                                  correlation_id=correlation_id)
    except BatchRefused as exc:
        await s.rollback()
        return False, str(exc)
    if added.refused:
        await s.rollback()
        return False, added.refused[0].reason
    record_audit(
        s, action="batch.reports_added", path=AuditPath.FILINGS, subject_type="processing_batch",
        subject_id=batch_id, company_id=company_id, user_id=user_id,
        actor_kind=ActorKind.USER, summary="added 1 Report to a Batch",
        details={"doc_ids": [doc_id], "refused": []})
    await s.commit()
    return added.running, None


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
    filename, doc_key, version, fiscal_year, checksum = (
        doc.filename, doc.doc_key, doc.version, doc.fiscal_year, doc.checksum)
    await erase_report(session, doc=doc, store=store, services=erase_services)
    record_audit(
        session, action="report.deleted", path=AuditPath.FILINGS, subject_type="report",
        subject_id=doc_id, company_id=company_id, user_id=invitee_id,
        actor_kind=ActorKind.USER,
        summary=f"deleted {filename or doc_id} (version {version} of {doc_key})",
        details={"filename": filename, "doc_key": doc_key, "version": version,
                 "fiscal_year": fiscal_year, "checksum": checksum},
    )
    await session.commit()
    await after_erase(session, doc_id=doc_id, store=store, company_id=company_id,
                      checksum=checksum, services=erase_services)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
