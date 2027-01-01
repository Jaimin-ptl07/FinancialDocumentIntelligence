"""Documents' HTTP surface: Report intake and reads, stage triggers, stage
status and staleness, artifact and source-file reads, and the costing routes
(per Report, per API job, corpus-wide).

Its routes are interleaved with other modules' routes in the app's route
table, so they are split into several routers that
`fdi.api.router.include_routers` includes at their original positions (the route table records
registration order):

- `ping_router`: POST /ping-job, before jobs' GET /jobs.
- `staleness_router`: GET /docs/{id}/stale, POST /docs/{id}/reprocess, after the
  app-level job status/result routes.
- `intake_router`: POST /documents, GET /documents/{id}, GET /documents, after
  the eval routes.
- `router`: the stage triggers, stage status, artifacts, costs, job usage and
  source file, after DELETE /documents/{id}.
- `costing_router`: GET /costing, last.
- `processing_router`: /api/v1/reports/{id}/processing, a Report's status in plain words,
  and its Retry.

All of them are protected: app.py includes each with the access-token
dependency.
"""

import uuid
from urllib.parse import quote

import structlog
from fastapi import (
    APIRouter,
    File,
    Form,
    HTTPException,
    Query,
    Response,
    UploadFile,
    status,
)
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.core.config import Settings, get_settings
from fdi.infrastructure.db.engine import SessionDep, SessionFactoryDep
from fdi.modules.audit import audited, record_audit
from fdi.modules.audit.domain.events import ActorKind, AuditPath
from fdi.modules.documents.dependencies import (
    DispatcherDep,
    ReportStatusesDep,
    ResolverDep,
    StoreDep,
)
from fdi.modules.documents.models import Document
from fdi.modules.documents.repositories.documents import DocumentRepository
from fdi.modules.documents.repositories.registry import (
    CostBySource,
    RegistryRepository,
    UsageEventRecord,
)
from fdi.modules.documents.schemas import (
    CorpusCostView,
    CostBySourceView,
    DocumentCostSummaryView,
    DocumentCostView,
    DocumentListView,
    DocumentSummaryView,
    DocumentUsageEventsView,
    DocumentVersionsView,
    DocumentView,
    EmbeddingTriggerView,
    GraphLoadTriggerView,
    JobUsageView,
    OcrTriggerView,
    ProcessingOut,
    ReprocessView,
    RetryIn,
    SemanticTriggerView,
    StageStatusView,
    StagesView,
    StaleView,
    UsageEventView,
)
from fdi.modules.documents.services.intake import document_key, intake_document
from fdi.modules.documents.services.processing import (
    HeldByBatch,
    ReportBusy,
    request_processing,
)
from fdi.modules.documents.services.report_retry import (
    AcceptedCost,
    CostNotAccepted,
    NothingToRetry,
    retry_processing,
)
from fdi.modules.documents.services.status import public_failure
from fdi.modules.identity import CurrentUserDep, is_admin
from fdi.modules.jobs import (
    RETRIES,
    UPLOADS,
    JobAccepted,
    JobRepository,
    RateLimitsDep,
    admit_retry,
    admit_upload,
    refund,
    set_quota_headers,
)
from fdi.modules.usage import UsagePrices
from fdi.observability.correlation import CorrelationIdDep
from fdi.shared.llm.pricing import ocr_cost_inr

log = structlog.get_logger(__name__)

ping_router = APIRouter()
staleness_router = APIRouter()
intake_router = APIRouter()
router = APIRouter()
costing_router = APIRouter()
processing_router = APIRouter(prefix="/reports", tags=["reports"])


async def _start(
    session: SessionDep, resolver: ResolverDep, dispatcher: DispatcherDep, *, doc_id: str,
    stage: str, user_id: str, correlation_id: str,
) -> None:
    """Queue `stage`, with everything after it that it puts out of date, and send it.
    The broker may be down: the step is committed, and the relay sends it."""
    try:
        await request_processing(session, resolver, doc_id=doc_id, from_stage=stage,
                                 requested_by=user_id, correlation_id=correlation_id)
    except HeldByBatch:  # 409 (`fdi.api.errors`)
        raise
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=f"document {doc_id} not found") from exc
    await session.commit()
    log.info("pipeline.queued", doc_id=doc_id, stage=stage)
    await dispatcher.flush()


@ping_router.post("/ping-job", status_code=status.HTTP_202_ACCEPTED, response_model=JobAccepted)
async def create_ping_job(
    session: SessionDep, resolver: ResolverDep, correlation_id: CorrelationIdDep,
    dispatcher: DispatcherDep, user_id: CurrentUserDep,
) -> JobAccepted:
    """Persist the document and its "ping" step together. A worker picks it up.

    The id arrives already bound and already validated from
    `CorrelationIdMiddleware`, so it is known to fit the correlation kwarg's
    varchar(36) once the worker records a `stage_run`. Reading the header here
    instead -- which is where it started -- put an unvalidated client string into
    that column, and PostgreSQL raises rather than truncates: a 37-character
    `X-Request-ID` returned a 500.
    """
    doc_id = str(uuid.uuid4())
    await RegistryRepository(session).create_document(doc_id)
    await _start(session, resolver, dispatcher, doc_id=doc_id, stage="ping", user_id=user_id,
                 correlation_id=correlation_id)
    return JobAccepted(job_id=doc_id, correlation_id=correlation_id, status="queued")


@staleness_router.get("/docs/{doc_id}/stale", response_model=StaleView)
async def get_stale(doc_id: str, session: SessionDep, resolver: ResolverDep) -> StaleView:
    """Which stages are stale for this document, per the resolver's topology.

    Staleness is decided from recorded facts (stage_run rows), never by
    reading artifact bodies -- see `fdi.modules.documents.pipeline.resolver`.
    """
    facts = await RegistryRepository(session).runs_for_document(doc_id)
    return StaleView(stale=resolver.stale(facts))


@staleness_router.post(
    "/docs/{doc_id}/reprocess",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=ReprocessView,
)
async def reprocess(
    doc_id: str,
    session: SessionDep,
    resolver: ResolverDep,
    correlation_id: CorrelationIdDep,
    dispatcher: DispatcherDep,
    user_id: CurrentUserDep,
    from_: str = Query(alias="from"),
) -> ReprocessView:
    """Run `from` again and then everything after it, in the Report's open Processing
    run or a new one. 422 for a stage that does not exist."""
    if from_ not in resolver.topological_order():
        raise HTTPException(status_code=422, detail=f"unknown stage {from_!r}")
    await _start(session, resolver, dispatcher, doc_id=doc_id, stage=from_, user_id=user_id,
                 correlation_id=correlation_id)
    return ReprocessView(dispatched=[from_])


# --------------------------------------------------------------------------
# Task 6: document intake (upload + reads).
# --------------------------------------------------------------------------


def _view(doc: Document) -> DocumentView:
    return DocumentView(
        id=doc.id,
        checksum=doc.checksum,
        filename=doc.filename,
        byte_size=doc.byte_size,
        doc_key=doc.doc_key,
        version=doc.version,
        content_type=doc.content_type,
    )


@intake_router.post("/documents", status_code=status.HTTP_201_CREATED, response_model=DocumentView)
@audited("report.uploaded")
async def upload_document(
    session_factory: SessionFactoryDep,
    store: StoreDep,
    limits: RateLimitsDep,
    response: Response,
    user_id: CurrentUserDep,
    file: UploadFile = File(...),
    doc_key: str | None = Form(default=None),
) -> DocumentView:
    if file.content_type != "application/pdf":
        raise HTTPException(status_code=415, detail="only application/pdf is accepted")
    data = await file.read()
    cap = get_settings().max_upload_mb * 1024 * 1024
    if len(data) > cap:
        raise HTTPException(
            status_code=413, detail=f"file exceeds {get_settings().max_upload_mb} MB"
        )
    # Metered only once the upload is acceptable (T7): a 415/413 costs nothing.
    quota = await admit_upload(limits, user_id)

    async def audit(session: AsyncSession, doc: Document) -> None:
        # Only a new Report version is a change; re-sending known bytes is not.
        record_audit(
            session, action="report.uploaded", path=AuditPath.FILINGS, subject_type="report",
            subject_id=doc.id, user_id=user_id, actor_kind=ActorKind.USER,
            summary=f"uploaded {doc.filename} as version {doc.version} of {doc.doc_key}",
            details={"filename": doc.filename, "doc_key": doc.doc_key, "version": doc.version,
                     "byte_size": doc.byte_size, "checksum": doc.checksum},
        )

    try:
        doc = await intake_document(
            pdf=data,
            filename=file.filename or "upload.pdf",
            doc_key=doc_key or file.filename or "upload.pdf",
            content_type="application/pdf",
            session_factory=session_factory,
            store=store,
            on_created=audit,
        )
    except Exception:
        await refund(limits, UPLOADS, user_id, window_start=quota.window_start)
        raise
    set_quota_headers(response, quota)
    return _view(doc)


@intake_router.get("/documents/{doc_id}", response_model=DocumentView)
async def get_document(doc_id: str, session: SessionDep) -> DocumentView:
    doc = await DocumentRepository(session).get(doc_id)
    if doc is None:
        raise HTTPException(status_code=404, detail=f"document {doc_id} not found")
    return _view(doc)


@intake_router.get("/documents", response_model=None)
async def list_documents(
    session: SessionDep,
    doc_key: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> DocumentVersionsView | DocumentListView:
    """Two modes on one path.

    `?doc_key=` -> every version of that key, ascending, exactly as this
    route has always behaved (SP-17's extractor flow and the SP-18 frontend
    both call it that way; changing the shape would break them).

    No `doc_key` -> the corpus list a real UI needs: the latest version per
    doc_key, each with a stage summary, paginated. `response_model=None` +
    a union return annotation is what lets one path serve both: a declared
    `response_model` would coerce one shape into the other and silently drop
    half of each.
    """
    repo = DocumentRepository(session)
    if doc_key is not None:
        docs = await repo.list_by_doc_key(doc_key)
        return DocumentVersionsView(versions=[_view(d) for d in docs])

    rows, total = await repo.list_latest_per_doc_key(limit=limit, offset=offset)
    counts = await RegistryRepository(session).latest_run_status_counts([d.id for d in rows])
    return DocumentListView(
        documents=[
            DocumentSummaryView(
                id=d.id,
                checksum=d.checksum,
                filename=d.filename,
                byte_size=d.byte_size,
                doc_key=d.doc_key,
                version=d.version,
                content_type=d.content_type,
                stage_counts=counts.get(d.id, {}),
            )
            for d in rows
        ],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post(
    "/documents/{doc_id}/ocr",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=OcrTriggerView,
)
async def trigger_ocr(
    doc_id: str, session: SessionDep, resolver: ResolverDep, correlation_id: CorrelationIdDep,
    dispatcher: DispatcherDep, user_id: CurrentUserDep,
) -> OcrTriggerView:
    await _start(session, resolver, dispatcher, doc_id=doc_id, stage="ocr", user_id=user_id,
                 correlation_id=correlation_id)
    return OcrTriggerView(doc_id=doc_id, stage="ocr")


@router.post(
    "/documents/{doc_id}/semantic",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=SemanticTriggerView,
)
async def trigger_semantic(
    doc_id: str, session: SessionDep, resolver: ResolverDep, correlation_id: CorrelationIdDep,
    dispatcher: DispatcherDep, user_id: CurrentUserDep,
) -> SemanticTriggerView:
    await _start(session, resolver, dispatcher, doc_id=doc_id, stage="semantic", user_id=user_id,
                 correlation_id=correlation_id)
    return SemanticTriggerView(doc_id=doc_id, stage="semantic")


@router.post(
    "/documents/{doc_id}/embedding",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=EmbeddingTriggerView,
)
async def trigger_embedding(
    doc_id: str, session: SessionDep, resolver: ResolverDep, correlation_id: CorrelationIdDep,
    dispatcher: DispatcherDep, user_id: CurrentUserDep,
) -> EmbeddingTriggerView:
    await _start(session, resolver, dispatcher, doc_id=doc_id, stage="embedding", user_id=user_id,
                 correlation_id=correlation_id)
    return EmbeddingTriggerView(doc_id=doc_id, stage="embedding")


@router.post(
    "/documents/{doc_id}/graph_load",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=GraphLoadTriggerView,
)
async def trigger_graph_load(
    doc_id: str, session: SessionDep, resolver: ResolverDep, correlation_id: CorrelationIdDep,
    dispatcher: DispatcherDep, user_id: CurrentUserDep,
) -> GraphLoadTriggerView:
    await _start(session, resolver, dispatcher, doc_id=doc_id, stage="graph_load", user_id=user_id,
                 correlation_id=correlation_id)
    return GraphLoadTriggerView(doc_id=doc_id, stage="graph_load")


# --------------------------------------------------------------------------
# Task 1 (SP-18): per-document stage status + artifact-body proxy.
# --------------------------------------------------------------------------


@router.get("/documents/{doc_id}/stages", response_model=StagesView)
async def document_stages(
    doc_id: str, session: SessionDep, user_id: CurrentUserDep
) -> StagesView:
    """`error` is the technical text for an admin, and a plain sentence for others."""
    repo = RegistryRepository(session)
    if await repo.get_document(doc_id) is None:
        raise HTTPException(status_code=404, detail=f"document {doc_id} not found")
    runs = await repo.latest_runs(doc_id)
    admin = await is_admin(session, user_id)
    return StagesView(
        stages=[
            StageStatusView(
                name=name, status=run.status,
                error=run.failure if admin else public_failure(run))
            for name, run in sorted(runs.items())
        ]
    )


@router.get("/documents/{doc_id}/artifacts/{stage}")
async def document_artifact(
    doc_id: str, stage: str, session: SessionDep, store: StoreDep
) -> dict[str, object]:
    # `latest_completed_run`, not `latest_run`: a re-run in flight adds a newer
    # row with a NULL artifact_key, and answering 404 from it would hide an
    # artifact that exists and is still the best answer available.
    run = await RegistryRepository(session).latest_completed_run(doc_id, stage)
    if run is None or run.artifact_key is None:
        raise HTTPException(status_code=404, detail=f"no {stage} artifact for document {doc_id}")
    body = await store.get_json(run.artifact_key)
    return dict(body)


def _priced_source(row: CostBySource, settings: Settings) -> CostBySourceView:
    source = row["source"]
    if source == "ocr":
        cost = ocr_cost_inr(row["page_count"], settings.ocr_cost_per_page_inr)
    else:
        cost = row["cost_usd"] * settings.usd_to_inr_rate
    return CostBySourceView(
        source=source, call_count=row["call_count"],
        page_count=row["page_count"], input_tokens=row["input_tokens"],
        output_tokens=row["output_tokens"], duration_ms=row["duration_ms"],
        cost_inr=cost,
    )


@router.get("/documents/{doc_id}/cost", response_model=DocumentCostView)
async def document_cost(doc_id: str, session: SessionDep) -> DocumentCostView:
    repo = RegistryRepository(session)
    if await repo.get_document(doc_id) is None:
        raise HTTPException(status_code=404, detail=f"document {doc_id} not found")
    settings = get_settings()
    by_source = [
        _priced_source(r, settings)
        for r in await repo.document_cost_by_source(
            doc_id, prices=UsagePrices.from_settings(settings))
    ]
    return DocumentCostView(
        doc_id=doc_id,
        total_cost_inr=sum(r.cost_inr for r in by_source),
        by_source=by_source,
    )


@router.get("/jobs/{job_id}/usage", response_model=JobUsageView)
async def get_job_usage(job_id: str, session: SessionDep, user_id: CurrentUserDep) -> JobUsageView:
    """The LLM spend one of the caller's API jobs has made so far (S1.3:
    the eval harness's cost per item). Ownership is part of the lookup, as
    for GET /jobs/{id}: someone else's job is the same 404 as no job. Rows
    are read by job, not correlation id -- that is caller-supplied, so an
    Invitee could otherwise stamp a job with someone else's and read both."""
    job = await JobRepository(session).get_for_user(job_id, user_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"job {job_id} not found")
    settings = get_settings()
    by_source = [
        _priced_source(r, settings)
        for r in await RegistryRepository(session).job_cost_by_source(
            job.id, prices=UsagePrices.from_settings(settings))
    ]
    return JobUsageView(
        job_id=job.id,
        correlation_id=job.correlation_id,
        call_count=sum(s.call_count for s in by_source),
        input_tokens=sum(s.input_tokens for s in by_source),
        output_tokens=sum(s.output_tokens for s in by_source),
        duration_ms=sum(s.duration_ms for s in by_source),
        total_cost_inr=sum(s.cost_inr for s in by_source),
        by_source=by_source,
    )


def _priced_event(row: UsageEventRecord, settings: Settings) -> UsageEventView:
    if row["kind"] == "ocr":
        cost = ocr_cost_inr(row["page_count"], settings.ocr_cost_per_page_inr)
    else:
        cost = row["cost_usd"] * settings.usd_to_inr_rate
    return UsageEventView(
        id=row["id"], kind=row["kind"], source=row["source"], model=row["model"],
        page_count=row["page_count"], input_tokens=row["input_tokens"],
        output_tokens=row["output_tokens"], duration_ms=row["duration_ms"],
        stage_run_id=row["stage_run_id"], correlation_id=row["correlation_id"],
        created_at=row["created_at"], cost_inr=cost,
    )


@router.get("/documents/{doc_id}/cost/events", response_model=DocumentUsageEventsView)
async def document_cost_events(doc_id: str, session: SessionDep) -> DocumentUsageEventsView:
    """Every individual OCR/LLM call for one document -- the raw per-call
    detail behind GET /documents/{doc_id}/cost's per-source totals."""
    repo = RegistryRepository(session)
    if await repo.get_document(doc_id) is None:
        raise HTTPException(status_code=404, detail=f"document {doc_id} not found")
    settings = get_settings()
    events = [
        _priced_event(r, settings)
        for r in await repo.document_usage_events(
            doc_id, prices=UsagePrices.from_settings(settings))
    ]
    return DocumentUsageEventsView(doc_id=doc_id, events=events)


def _content_disposition(filename: str | None) -> str:
    """`inline` + BOTH filename forms (RFC 6266).

    `filename=` must be a quoted ASCII token: a real filing named
    "ACME -- FY24.pdf" with an em dash puts a non-latin-1 byte into a header
    value, which the ASGI server rejects outright. So the plain form is
    sanitized (every non-ASCII / quote / control byte -> "_") and the true
    name is carried alongside in the RFC 5987 `filename*` form, which every
    current browser prefers when present. Absent filename -> "document.pdf".
    """
    name = filename or "document.pdf"
    ascii_name = "".join(c if 32 <= ord(c) < 127 and c not in '"\\' else "_" for c in name)
    return f"inline; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name)}"


@router.get("/documents/{doc_id}/file")
async def document_file(doc_id: str, session: SessionDep, store: StoreDep) -> Response:
    """The source PDF, proxied through this API rather than presigned.

    SP-18 sec 2 decision 1: a browser fetching MinIO directly would need
    MinIO's own CORS configured, so artifact bodies come through the
    already-CORS'd API instead. An embedded PDF viewer is exactly that case,
    so it keeps the same posture -- `presigned_get_url` stays available on
    /jobs for direct downloads.

    HTTP range support is DEFERRED, not forgotten: `ArtifactStore.get_raw`
    is built around reading a whole body and then close()/release_conn()
    (see its own comment on what leaks once the body stops being read
    whole), so ranges need a new streaming `get_range` on the storage layer
    plus Range/If-Range parsing and 206/416 handling. Until then this
    deliberately emits NO `Accept-Ranges` header -- advertising `bytes` and
    then ignoring the header is what makes a viewer render garbage.
    """
    doc = await DocumentRepository(session).get(doc_id)
    if doc is None:
        raise HTTPException(status_code=404, detail=f"document {doc_id} not found")
    if not doc.checksum:
        raise HTTPException(
            status_code=404, detail=f"no source file for document {doc_id} (no checksum)"
        )
    key = document_key(doc.checksum)
    if not await store.exists(key):
        raise HTTPException(
            status_code=404, detail=f"no source file for document {doc_id} at {key}"
        )
    data = await store.get_bytes(key)
    return Response(
        content=data,
        media_type="application/pdf",
        headers={
            "Content-Disposition": _content_disposition(doc.filename),
            "Content-Length": str(len(data)),
        },
    )


@costing_router.get("/costing", response_model=CorpusCostView)
async def costing(session: SessionDep) -> CorpusCostView:
    """The dedicated costing dashboard: corpus-wide total, a breakdown by
    usage source, and a per-document listing sorted by spend descending.
    Distinct from GET /analytics, which mixes pipeline throughput with a
    lighter `cost_inr` column -- this route exists for "what am I actually
    spending, and on what" as its own question, not a side note on
    pipeline health.
    """
    registry = RegistryRepository(session)
    settings = get_settings()

    prices = UsagePrices.from_settings(settings)
    by_source = [
        _priced_source(r, settings) for r in await registry.corpus_cost_by_source(prices=prices)
    ]

    by_document = sorted(
        (
            DocumentCostSummaryView(
                doc_id=d["doc_id"], doc_key=d["doc_key"], filename=d["filename"],
                total_cost_inr=(
                    ocr_cost_inr(d["ocr_page_count"], settings.ocr_cost_per_page_inr)
                    + d["llm_cost_usd"] * settings.usd_to_inr_rate
                ),
            )
            for d in await registry.corpus_cost_by_document(prices=prices)
        ),
        key=lambda v: v.total_cost_inr,
        reverse=True,
    )

    return CorpusCostView(
        total_cost_inr=sum(r.cost_inr for r in by_source),
        by_source=by_source,
        by_document=by_document,
    )


# --- what happened to a Report, and its Retry (E2 spec §9) --------------------


def _no_report(doc_id: str) -> HTTPException:
    return HTTPException(status_code=404, detail=f"report {doc_id} not found")


@processing_router.get("/{doc_id}/processing", response_model=ProcessingOut)
async def report_processing(
    doc_id: str, session: SessionDep, statuses: ReportStatusesDep
) -> ProcessingOut:
    status_now = await statuses.one(session, doc_id)
    if status_now is None:
        raise _no_report(doc_id)
    return status_now


@processing_router.post(
    "/{doc_id}/processing/retry", status_code=status.HTTP_202_ACCEPTED,
    response_model=ProcessingOut)
@audited("report.processing_retried")
async def retry_report_processing(
    doc_id: str,
    session: SessionDep,
    resolver: ResolverDep,
    dispatcher: DispatcherDep,
    statuses: ReportStatusesDep,
    limits: RateLimitsDep,
    response: Response,
    correlation_id: CorrelationIdDep,
    user_id: CurrentUserDep,
    body: RetryIn | None = None,
) -> ProcessingOut:
    """Ask again for what failed or is missing. What is saved is not paid for again.

    Send the cost the status showed: `accepted_cost_inr`, or `accept_unknown_cost` where it
    was null. 409 says why in `reason`: `cost_not_accepted` (it costs more now, or cannot be
    told; `processing` has the new status), `nothing_to_retry` or `being_processed`. What is
    refused uses up none of the day's retries, nor does a press that finds all of it asked
    for already."""
    agreed = body or RetryIn()
    try:
        retry = await retry_processing(
            session, resolver, statuses, doc_id=doc_id, user_id=user_id,
            accepted=AcceptedCost(agreed.accepted_cost_inr, agreed.accept_unknown_cost),
            correlation_id=correlation_id)
    except CostNotAccepted as exc:
        raise _conflict("cost_not_accepted", "the cost of this Retry has to be accepted first",
                        processing=exc.processing) from exc
    except ReportBusy as exc:
        raise _conflict("being_processed", "this Report is being processed already") from exc
    except NothingToRetry as exc:
        raise _conflict(
            "nothing_to_retry", "nothing in this Report needs to be retried") from exc
    except ValueError as exc:  # the Report, or the run to retry, was deleted
        raise _no_report(doc_id) from exc
    if retry.steps:
        quota = await admit_retry(limits, user_id)
        try:
            doc = await RegistryRepository(session).get_document(doc_id)
            name = doc.filename if doc is not None else None
            record_audit(
                session, action="report.processing_retried", path=AuditPath.FILINGS,
                subject_type="report", subject_id=doc_id,
                company_id=doc.company_id if doc is not None else None,
                user_id=user_id, actor_kind=ActorKind.USER,
                summary=f"retried the processing of Report {name or doc_id}",
                details={"processing_run_id": retry.run_id, "joined": not retry.created,
                         "steps": list(retry.steps), "expected_cost_inr": retry.cost.inr})
            await session.commit()
        except Exception:
            await refund(limits, RETRIES, user_id, window_start=quota.window_start)
            raise
        set_quota_headers(response, quota)
        await dispatcher.flush()
    else:
        await session.rollback()  # nothing was written: let go of the Report's lock
    status_now = await statuses.one(session, doc_id)
    if status_now is None:  # deleted since
        raise _no_report(doc_id)
    return status_now


def _conflict(reason: str, message: str, **more: object) -> HTTPException:
    return HTTPException(
        status_code=409, detail={"message": message, "reason": reason} | more)
