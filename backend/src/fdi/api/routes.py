"""HTTP surface."""

import contextlib
import uuid
from collections.abc import Awaitable, Callable, Mapping
from typing import cast
from urllib.parse import quote

import sqlalchemy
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

from fdi.api import limits as ratelimit
from fdi.api.audit import audited
from fdi.api.auth import CurrentUserDep
from fdi.api.deps import (
    AgentBudgetDep,
    AgentClientDep,
    AgentGraphsDep,
    CandidatesDep,
    CorrelationIdDep,
    DispatcherDep,
    EmbedderDep,
    EntityThresholdDep,
    ExtractionSchemaPathDep,
    ExtractorClientDep,
    GraphStoreDep,
    JobDispatcherDep,
    RateLimitsDep,
    ResolverDep,
    SessionDep,
    SessionFactoryDep,
    StoreDep,
    VectorStoreDep,
)
from fdi.api.job_submit import submit_job as _submit_job
from fdi.api.schemas import (
    AnalyticsView,
    AskRequest,
    AskResponse,
    ConceptCompareRequest,
    ConceptComparisonView,
    ConceptLookupView,
    CorpusCostView,
    CorpusTotalsView,
    CostBySourceView,
    DocumentCostSummaryView,
    DocumentCostView,
    DocumentListView,
    DocumentStructureView,
    DocumentSummaryView,
    DocumentUsageEventsView,
    DocumentVersionsView,
    DocumentView,
    EmbeddingTriggerView,
    EntitiesView,
    EntityResolveRequest,
    EntityTimelineView,
    EvalRequest,
    EvalResultView,
    ExtractDocumentView,
    ExtractRequest,
    GraphLoadTriggerView,
    GraphNeighborsRequest,
    GraphNeighborsView,
    HybridSearchRequest,
    HybridSearchResultsView,
    HybridSearchResultView,
    JobAccepted,
    JobListView,
    JobUsageView,
    JobView,
    KeywordHitView,
    KeywordSearchRequest,
    KeywordSearchResultsView,
    LeaderboardEntry,
    LeaderboardView,
    OcrTriggerView,
    ReadingOrderView,
    ReadyView,
    ReprocessView,
    SchemaValidateRequest,
    SchemaValidationView,
    SchemaView,
    SchemaWriteRequest,
    SearchRequest,
    SearchResultsView,
    SearchResultView,
    SemanticTriggerView,
    StageStatusView,
    StagesView,
    StageThroughputView,
    StaleView,
    TablesView,
    UsageEventView,
    VectorSearchRequest,
    VectorSearchResultsView,
    VectorSearchResultView,
)
from fdi.core.audit import ActorKind, AuditPath
from fdi.core.extractor import parse_field_specs
from fdi.core.ontology import CanonicalConcept
from fdi.core.pricing import llm_cost_inr, ocr_cost_inr
from fdi.core.schema import bump_patch_version, validate_extraction_schema
from fdi.pipeline.agent_runs import AgentRunService
from fdi.pipeline.crossdoc import resolve_entities
from fdi.pipeline.entities import compare_concept_across_versions, entity_timeline
from fdi.pipeline.financial_facts import FinancialFactService
from fdi.pipeline.graphquery import (
    document_structure as document_structure_query,
)
from fdi.pipeline.graphquery import (
    neighbors as neighbors_query,
)
from fdi.pipeline.graphquery import (
    reading_order as reading_order_query,
)
from fdi.pipeline.graphstore import GraphStore
from fdi.pipeline.intake import document_key, intake_document
from fdi.pipeline.jobs import (
    DocumentNotFound,
    DocumentNotIndexed,
    JobKind,
    indexed_document,
)
from fdi.pipeline.retrieval_service import RetrievalService, legacy_search
from fdi.pipeline.schema_store import load_schema, save_schema
from fdi.pipeline.supervisor import SUPERVISOR_GRAPH
from fdi.pipeline.tables import concept_lookup, get_tables
from fdi.platform.broker.health import check_broker
from fdi.platform.config import Settings, get_settings
from fdi.platform.db.audit_repository import record_audit
from fdi.platform.db.models import ApiJob, Document
from fdi.platform.db.repository import (
    CostBySource,
    DocumentRepository,
    EvalRepository,
    JobRepository,
    RegistryRepository,
    UsageEventRecord,
)

log = structlog.get_logger(__name__)

# TWO routers, one gate. Everything on `router` is protected: app.py includes
# it with the access-token dependency, so "every route except /health, /ready
# and /auth/* needs a token" (ADR-0002) is enforced at the include site, not
# by each route remembering. /health and /ready live on `public_router`
# because infrastructure probes must never depend on credentials -- an
# unauthenticated kubelet restarting the API is worse than any hole the probe
# could leak.
router = APIRouter()
public_router = APIRouter()


@public_router.get("/health")
async def health() -> dict[str, str]:
    """Liveness only. Must never touch a backend, or a DB blip restarts the API.

    Takes no `SessionDep`/`StoreDep` *by construction*, which is the only thing
    that actually enforces this -- a dependency here would open a connection
    before the body ran, and the body would still look backend-free.
    """
    return {"status": "ok"}


async def _probe(name: str, check: Callable[[], Awaitable[object]]) -> bool:
    """Run one readiness check. Never raises; a probe that can raise cannot report.

    The `log` call is suppressed for the same reason `api.errors._unhandled`
    suppresses its own: an unconfigured structlog renders through rich, which is
    unencodable on cp1252 stdout, and the UnicodeEncodeError would escape this
    `except` and turn a clean 503 into a bodyless 500 -- i.e. the endpoint whose
    entire job is to report the outage becomes a second outage. This is the only
    class of place that earns the suppression: `/ready` and the 500 handler are
    the two responses that ARE the diagnostic. `pipeline.queued` below is
    deliberately NOT suppressed -- a broken logger on the normal path should be
    loud.

    `warning` + `repr`, not `exception`: an orchestrator polls /ready every few
    seconds, so a full traceback per poll against a down backend is a log flood
    that buries the first one -- which is the only one that says when it started.
    """
    try:
        await check()
        return True
    except Exception as exc:
        with contextlib.suppress(Exception):
            log.warning(f"ready.{name}_failed", error=repr(exc))
        return False


@public_router.get("/ready", response_model=ReadyView)
async def ready(session: SessionDep, store: StoreDep, response: Response) -> ReadyView:
    """Readiness: can this instance actually serve traffic?

    All three backends are probed because /ping-job needs all three: it writes a
    row, the worker reads the bucket, and the publish goes to the broker. A
    `broker=True` literal -- which is what this endpoint shipped as -- is not a
    cheap approximation of that, it is a field that reports success without
    looking, on the one endpoint whose only product is the looking.
    """
    postgres_ok = await _probe(
        "postgres", lambda: session.execute(sqlalchemy.text("SELECT 1"))
    )
    s3_ok = await _probe("s3", store.ensure_bucket)
    broker_ok = await _probe("broker", lambda: check_broker(get_settings().broker_url))

    view = ReadyView(postgres=postgres_ok, s3=s3_ok, broker=broker_ok)
    if not (postgres_ok and s3_ok and broker_ok):
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return view


@router.post("/ping-job", status_code=status.HTTP_202_ACCEPTED, response_model=JobAccepted)
async def create_ping_job(
    session: SessionDep, correlation_id: CorrelationIdDep, dispatcher: DispatcherDep
) -> JobAccepted:
    """Persist the document, publish a "ping" stage run. The worker picks it up.

    The id arrives already bound and already validated from
    `CorrelationIdMiddleware`, so it is known to fit the correlation kwarg's
    varchar(36) once the worker records a `stage_run`. Reading the header here
    instead -- which is where it started -- put an unvalidated client string into
    that column, and PostgreSQL raises rather than truncates: a 37-character
    `X-Request-ID` returned a 500.

    Publishing goes through an injected `StageDispatcher` rather than an inline
    `from fdi.workers.tasks import run_stage_task`. That import was a real
    layering violation, not a formality: `api` and `workers` are independent
    siblings, and a function-local import evades the eye but not the import
    graph -- lint-imports reported it at this line. The seam lives in
    `fdi.pipeline.dispatch`, below both, and the concrete task is chosen in
    `api/app.py`'s lifespan.
    """
    doc_id = str(uuid.uuid4())
    await RegistryRepository(session).create_document(doc_id)
    await session.commit()

    dispatcher.dispatch(doc_id, "ping", correlation_id)
    log.info("pipeline.queued", doc_id=doc_id, stage="ping")

    return JobAccepted(job_id=doc_id, correlation_id=correlation_id, status="queued")


@router.get("/jobs", response_model=JobListView)
async def list_jobs(
    session: SessionDep,
    user_id: CurrentUserDep,
    kind: JobKind | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
) -> JobListView:
    """The caller's own API jobs, newest first -- what a UI reloads to
    recover a job it lost track of. Never anyone else's."""
    jobs = await JobRepository(session).list_for_user(user_id, kind=kind, limit=limit)
    return JobListView(jobs=[_api_job_view(job) for job in jobs])


def _api_job_view(job: ApiJob) -> JobView:
    return JobView(
        job_id=job.id,
        status=job.status,
        kind=job.kind,
        correlation_id=job.correlation_id,
        error=job.error,
    )


@router.get("/jobs/{job_id}", response_model=JobView)
async def get_job(
    job_id: str, session: SessionDep, store: StoreDep, user_id: CurrentUserDep
) -> JobView:
    """An API job (T5) if the caller owns one with this id, else a ping job.

    Ownership is part of the lookup (`get_for_user`): someone else's job is
    a plain 404 -- the same answer as no job at all, so ids do not leak.
    """
    api_job = await JobRepository(session).get_for_user(job_id, user_id)
    if api_job is not None:
        return _api_job_view(api_job)

    repo = RegistryRepository(session)
    if await repo.get_document(job_id) is None:
        raise HTTPException(status_code=404, detail=f"job {job_id} not found")

    run = await repo.latest_run(job_id, "ping")
    if run is None:
        # The document exists but the worker has not yet created a stage_run for
        # it -- these tests do not run the worker, so this is the steady state
        # right after `/ping-job` returns 202.
        return JobView(
            job_id=job_id, status="queued", artifact_key=None, artifact_url=None, error=None
        )

    artifact_url = None
    if run.artifact_key:
        artifact_url = await store.presigned_get_url(
            run.artifact_key, ttl_seconds=get_settings().artifact_url_ttl_seconds
        )

    return JobView(
        job_id=job_id,
        status=run.status,
        artifact_key=run.artifact_key,
        artifact_url=artifact_url,
        error=run.error,
    )


@router.get("/jobs/{job_id}/result", response_model=None)
async def get_job_result(job_id: str, session: SessionDep, user_id: CurrentUserDep) -> object:
    """A succeeded API job's body -- exactly what its route used to return
    inline, re-validated through the same view so the shape is unchanged.
    409 until the job has succeeded (poll GET /jobs/{id} for why not)."""
    job = await JobRepository(session).get_for_user(job_id, user_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"job {job_id} not found")
    if job.status != "succeeded":
        raise HTTPException(
            status_code=409, detail=f"job {job_id} has no result: it is {job.status}"
        )
    if job.kind == "ask":
        return AskResponse.model_validate(job.result)
    if job.kind == "extract":
        return ExtractDocumentView.model_validate(job.result)
    if job.kind == "eval":
        return EvalResultView.model_validate(job.result)
    if job.params.get("format") == "xbrl":
        return Response(content=str(job.result), media_type="application/xml")
    return job.result


async def _require_indexed(session: AsyncSession, doc_key: str) -> None:
    """Submit-time 404/409, so a request that can never succeed is refused
    now instead of queueing a job that will only fail."""
    try:
        await indexed_document(session, doc_key)
    except DocumentNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except DocumentNotIndexed as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/docs/{doc_id}/stale", response_model=StaleView)
async def get_stale(doc_id: str, session: SessionDep, resolver: ResolverDep) -> StaleView:
    """Which stages are stale for this document, per the resolver's topology.

    Staleness is decided from recorded facts (stage_run rows), never by
    reading artifact bodies -- see `fdi.pipeline.resolver`.
    """
    facts = await RegistryRepository(session).runs_for_document(doc_id)
    return StaleView(stale=resolver.stale(facts))


@router.post(
    "/docs/{doc_id}/reprocess",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=ReprocessView,
)
async def reprocess(
    doc_id: str,
    session: SessionDep,
    correlation_id: CorrelationIdDep,
    dispatcher: DispatcherDep,
    from_: str = Query(alias="from"),
) -> ReprocessView:
    """Dispatch `from_stage`; its successors chain themselves once it finishes.

    A thin slice of `resolver.plan(from_stage)`: only the requested stage is
    published here, not its whole downstream plan.
    """
    if await RegistryRepository(session).get_document(doc_id) is None:
        raise HTTPException(status_code=404, detail=f"document {doc_id} not found")
    dispatcher.dispatch(doc_id, from_, correlation_id)
    return ReprocessView(dispatched=[from_])


@router.post("/eval", status_code=status.HTTP_202_ACCEPTED, response_model=JobAccepted)
async def run_eval_endpoint(
    body: EvalRequest,
    session: SessionDep,
    candidates: CandidatesDep,
    dispatcher: JobDispatcherDep,
    limits: RateLimitsDep,
    response: Response,
    user_id: CurrentUserDep,
    correlation_id: CorrelationIdDep,
) -> JobAccepted:
    """Queue one candidate against one dataset version (T5); the job's
    result is `{run_id, aggregate}`. An unknown candidate is refused here;
    a missing dataset surfaces as the failed job's error."""
    if body.candidate not in candidates.all():
        raise HTTPException(status_code=404, detail=f"candidate {body.candidate!r} not found")
    return await _submit_job(
        session, dispatcher, limits, response, user_id=user_id, kind="eval",
        params=body.model_dump(), correlation_id=correlation_id,
    )


@router.get("/datasets/{name}/leaderboard", response_model=LeaderboardView)
async def leaderboard_endpoint(
    name: str, session: SessionDep, metric: str = Query(default="exact_match")
) -> LeaderboardView:
    rows = await EvalRepository(session).leaderboard(name, metric)
    return LeaderboardView(
        leaderboard=[
            LeaderboardEntry(candidate=c, version=v, aggregate=a) for (c, v, a) in rows
        ]
    )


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


@router.post("/documents", status_code=status.HTTP_201_CREATED, response_model=DocumentView)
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
    quota = await ratelimit.admit_upload(limits, user_id)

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
        await ratelimit.refund(limits, ratelimit.UPLOADS, user_id)
        raise
    ratelimit.set_quota_headers(response, quota)
    return _view(doc)


@router.get("/documents/{doc_id}", response_model=DocumentView)
async def get_document(doc_id: str, session: SessionDep) -> DocumentView:
    doc = await DocumentRepository(session).get(doc_id)
    if doc is None:
        raise HTTPException(status_code=404, detail=f"document {doc_id} not found")
    return _view(doc)


@router.get("/documents", response_model=None)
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


@router.delete("/documents/{doc_id}", status_code=status.HTTP_204_NO_CONTENT)
@audited("report.deleted")
async def delete_document(
    doc_id: str,
    session: SessionDep,
    store: StoreDep,
    graph_store: GraphStoreDep,
    vector_store: VectorStoreDep,
    user_id: CurrentUserDep,
) -> None:
    """Erase a filing so the same file can be re-uploaded and re-run from
    scratch -- Document.checksum is unique, so without this a re-upload of
    the same PDF just 404s into the old row instead of starting fresh.

    Fans out to every store a document can leave data in: Postgres (this
    row + its stage_run history), the artifact store (both the DAG-stage
    artifacts and any persisted extraction records), Neo4j, and Milvus. The
    two doc-scoped MinIO prefixes are deleted before the Postgres row, so a
    crash mid-delete leaves an orphaned MinIO prefix (harmless, re-deletable)
    rather than a Postgres row with no artifacts behind it.
    """
    repo = DocumentRepository(session)
    doc = await repo.get(doc_id)
    if doc is None:
        raise HTTPException(status_code=404, detail=f"document {doc_id} not found")
    company_id = doc.company_id
    filename, doc_key, version, fiscal_year = (
        doc.filename, doc.doc_key, doc.version, doc.fiscal_year)

    await store.delete_prefix(f"artifacts/{doc_id}/")
    await store.delete_prefix(f"extractions/{doc_id}/")
    if graph_store is not None:
        graph_store.delete_document(doc_id)
    if vector_store is not None:
        vector_store.delete_document(doc_id)

    await repo.delete(doc_id)
    record_audit(
        session, action="report.deleted", path=AuditPath.FILINGS, subject_type="report",
        subject_id=doc_id, company_id=company_id, user_id=user_id, actor_kind=ActorKind.USER,
        summary=f"deleted {filename or doc_id} (version {version} of {doc_key})",
        details={"filename": filename, "doc_key": doc_key, "version": version,
                 "fiscal_year": fiscal_year},
    )
    await session.commit()
    if company_id is not None:
        # Its Observations went with it (ON DELETE CASCADE); the Company's
        # Financial facts are re-derived from what remains (S5), so a fact the
        # deleted Report had won falls back to the next Report's figure.
        await FinancialFactService(session=session, store=store).rebuild_company(company_id)


@router.post(
    "/documents/{doc_id}/ocr",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=OcrTriggerView,
)
async def trigger_ocr(
    doc_id: str, session: SessionDep, correlation_id: CorrelationIdDep, dispatcher: DispatcherDep
) -> OcrTriggerView:
    if await RegistryRepository(session).get_document(doc_id) is None:
        raise HTTPException(status_code=404, detail=f"document {doc_id} not found")
    dispatcher.dispatch(doc_id, "ocr", correlation_id)
    return OcrTriggerView(doc_id=doc_id, stage="ocr")


@router.post(
    "/documents/{doc_id}/semantic",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=SemanticTriggerView,
)
async def trigger_semantic(
    doc_id: str, session: SessionDep, correlation_id: CorrelationIdDep, dispatcher: DispatcherDep
) -> SemanticTriggerView:
    if await RegistryRepository(session).get_document(doc_id) is None:
        raise HTTPException(status_code=404, detail=f"document {doc_id} not found")
    dispatcher.dispatch(doc_id, "semantic", correlation_id)
    return SemanticTriggerView(doc_id=doc_id, stage="semantic")


@router.post(
    "/documents/{doc_id}/embedding",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=EmbeddingTriggerView,
)
async def trigger_embedding(
    doc_id: str, session: SessionDep, correlation_id: CorrelationIdDep, dispatcher: DispatcherDep
) -> EmbeddingTriggerView:
    if await RegistryRepository(session).get_document(doc_id) is None:
        raise HTTPException(status_code=404, detail=f"document {doc_id} not found")
    dispatcher.dispatch(doc_id, "embedding", correlation_id)
    return EmbeddingTriggerView(doc_id=doc_id, stage="embedding")


@router.post(
    "/documents/{doc_id}/graph_load",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=GraphLoadTriggerView,
)
async def trigger_graph_load(
    doc_id: str, session: SessionDep, correlation_id: CorrelationIdDep, dispatcher: DispatcherDep
) -> GraphLoadTriggerView:
    if await RegistryRepository(session).get_document(doc_id) is None:
        raise HTTPException(status_code=404, detail=f"document {doc_id} not found")
    dispatcher.dispatch(doc_id, "graph_load", correlation_id)
    return GraphLoadTriggerView(doc_id=doc_id, stage="graph_load")


# --------------------------------------------------------------------------
# Task 1 (SP-18): per-document stage status + artifact-body proxy.
# --------------------------------------------------------------------------


@router.get("/documents/{doc_id}/stages", response_model=StagesView)
async def document_stages(doc_id: str, session: SessionDep) -> StagesView:
    repo = RegistryRepository(session)
    if await repo.get_document(doc_id) is None:
        raise HTTPException(status_code=404, detail=f"document {doc_id} not found")
    runs = await repo.latest_runs(doc_id)
    return StagesView(
        stages=[
            StageStatusView(name=name, status=run.status, error=run.error)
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
        cost = llm_cost_inr(
            row["input_tokens"], row["output_tokens"],
            input_usd_per_mtok=settings.llm_input_cost_per_mtok_usd,
            output_usd_per_mtok=settings.llm_output_cost_per_mtok_usd,
            usd_to_inr=settings.usd_to_inr_rate,
        )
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
    by_source = [_priced_source(r, settings) for r in await repo.document_cost_by_source(doc_id)]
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
        for r in await RegistryRepository(session).job_cost_by_source(job.id)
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
        cost = llm_cost_inr(
            row["input_tokens"], row["output_tokens"],
            input_usd_per_mtok=settings.llm_input_cost_per_mtok_usd,
            output_usd_per_mtok=settings.llm_output_cost_per_mtok_usd,
            usd_to_inr=settings.usd_to_inr_rate,
        )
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
    events = [_priced_event(r, settings) for r in await repo.document_usage_events(doc_id)]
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


# --------------------------------------------------------------------------
# Task 6 (SP-14): POST /search -- the first synchronous, task-free route.
# --------------------------------------------------------------------------


@router.post("/search", response_model=SearchResultsView)
async def search(
    body: SearchRequest, embedder: EmbedderDep, vector_store: VectorStoreDep
) -> SearchResultsView:
    missing = [
        name
        for name, svc in (("embedder", embedder), ("vector_store", vector_store))
        if svc is None
    ]
    if missing:
        raise HTTPException(
            status_code=503,
            detail=(
                f"search is not configured: missing {', '.join(missing)} "
                "(set FDI_MILVUS_URI -- embeddings run locally via BGE and need no endpoint/key)"
            ),
        )
    # `missing` above is a runtime check across a name/value tuple, which
    # mypy --strict cannot use to narrow `embedder`/`vector_store` themselves
    # (it only sees `svc is None` inside a comprehension, not a check against
    # either specific variable) -- these asserts are the narrowing, not a new
    # runtime possibility: `missing` being empty already guarantees both are
    # non-None.
    assert embedder is not None
    assert vector_store is not None
    [vector] = embedder.embed([body.query])
    hits = vector_store.search(vector, body.k)
    return SearchResultsView(
        results=[
            SearchResultView(
                id=str(h["id"]),
                score=float(h["score"]),  # type: ignore[arg-type]
                metadata=dict(cast(Mapping[str, object], h["metadata"])),
            )
            for h in hits
        ]
    )


# --------------------------------------------------------------------------
# RT-2: POST /retrieve/vector -- semantic search WITH text + citations,
# filterable by section_type (Milvus metadata) and/or doc_key/version (a
# Postgres join). POST /search above is UNCHANGED -- design spec
# docs/superpowers/specs/2026-07-18-rt2-vector-retrieval-design.md sec 2
# decision 5 -- /search stays the raw, never-dropping probe it always was;
# this route is the additive, citation-first tool the retrieval roadmap's
# vector_search(query, filters, k) describes.
# --------------------------------------------------------------------------


@router.post("/retrieve/vector", response_model=VectorSearchResultsView)
async def retrieve_vector(
    body: VectorSearchRequest,
    session: SessionDep,
    store: StoreDep,
    embedder: EmbedderDep,
    vector_store: VectorStoreDep,
) -> VectorSearchResultsView:
    missing = [
        name
        for name, svc in (("embedder", embedder), ("vector_store", vector_store))
        if svc is None
    ]
    if missing:
        raise HTTPException(
            status_code=503,
            detail=(
                f"retrieve/vector is not configured: missing {', '.join(missing)} "
                "(set FDI_MILVUS_URI -- embeddings run locally via BGE and need no endpoint/key)"
            ),
        )
    assert embedder is not None
    assert vector_store is not None
    filters = {
        "section_type": body.filters.section_type if body.filters else None,
        "doc_key": body.filters.doc_key if body.filters else None,
        "version": body.filters.version if body.filters else None,
    }
    service = RetrievalService(
        session=session, store=store, embedder=embedder, vector_store=vector_store
    )
    results = await legacy_search(
        service, session=session, query=body.query, k=body.k,
        section_type=cast(str | None, filters["section_type"]),
        doc_key=cast(str | None, filters["doc_key"]),
        version=cast(int | None, filters["version"]), channels=("dense",),
    )
    return VectorSearchResultsView(
        results=[VectorSearchResultView.model_validate(r) for r in results]
    )


# --------------------------------------------------------------------------
# Task 6 (SP-16): POST /entities/resolve -- cross-document entity resolution.
# --------------------------------------------------------------------------


@router.post("/entities/resolve", response_model=EntitiesView)
async def resolve_entities_route(
    body: EntityResolveRequest,
    session: SessionDep,
    store: StoreDep,
    default_threshold: EntityThresholdDep,
) -> EntitiesView:
    """Corpus-level cross-document entity resolution (on-demand, task-free like
    /search). Clusters documents on embedding similarity and returns entity
    records; body `threshold` overrides the configured default for this call.
    """
    threshold = body.threshold if body.threshold is not None else default_threshold
    result = await resolve_entities(session=session, store=store, threshold=threshold)
    return EntitiesView.model_validate(result)


# --------------------------------------------------------------------------
# RT-7: cross-document / entity retrieval -- doc_key-scoped filing timeline
# and cross-version concept comparison. `doc_key` IS the entity identity here
# (design spec docs/superpowers/specs/2026-07-18-rt7-crossdoc-entity-
# retrieval-design.md, decision 1) -- distinct from POST /entities/resolve's
# corpus-wide, embedding-similarity `entity_id`, which is recomputed per call
# and therefore not a stable route identifier.
# --------------------------------------------------------------------------


@router.get("/entities/{doc_key}/timeline", response_model=EntityTimelineView)
async def entity_timeline_route(
    doc_key: str, session: SessionDep, store: StoreDep
) -> EntityTimelineView:
    result = await entity_timeline(session=session, store=store, doc_key=doc_key)
    if result is None:
        raise HTTPException(status_code=404, detail=f"no documents for doc_key {doc_key!r}")
    return EntityTimelineView.model_validate(result)


@router.post("/entities/compare", response_model=ConceptComparisonView)
async def compare_concept_route(
    body: ConceptCompareRequest, session: SessionDep, store: StoreDep
) -> ConceptComparisonView:
    result = await compare_concept_across_versions(
        session=session, store=store, doc_key=body.doc_key, concept=body.concept
    )
    if result is None:
        raise HTTPException(status_code=404, detail=f"no documents for doc_key {body.doc_key!r}")
    return ConceptComparisonView.model_validate(result)


# --------------------------------------------------------------------------
# RT-6: structured financial retrieval over the `structure` artifact's
# canonicalized table grids. No new stage/artifact -- reads `structure` on
# demand via fdi.pipeline.tables, the same shape resolve_chunk (RT-1) reads
# `chunks`.
# --------------------------------------------------------------------------


@router.get("/documents/{doc_id}/tables", response_model=TablesView)
async def get_tables_route(
    doc_id: str, session: SessionDep, store: StoreDep, keyword: str | None = Query(default=None)
) -> TablesView:
    tables = await get_tables(session=session, store=store, doc_id=doc_id, keyword=keyword)
    if tables is None:
        raise HTTPException(
            status_code=404, detail=f"no structure artifact for document {doc_id}"
        )
    return TablesView.model_validate({"doc_id": doc_id, "tables": tables})


@router.get("/documents/{doc_id}/concepts/{concept}", response_model=ConceptLookupView)
async def concept_lookup_route(
    doc_id: str, concept: CanonicalConcept, session: SessionDep, store: StoreDep
) -> ConceptLookupView:
    rows = await concept_lookup(session=session, store=store, doc_id=doc_id, concept=concept)
    if rows is None:
        raise HTTPException(
            status_code=404, detail=f"no structure artifact for document {doc_id}"
        )
    return ConceptLookupView.model_validate(
        {"doc_id": doc_id, "concept": concept.value, "rows": rows}
    )


# --------------------------------------------------------------------------
# RT-9: POST /retrieve -- hybrid (RRF) retrieval over RT-2's vector_search +
# RT-9's bm25_search. `/documents/{id}/index_fts` and the Postgres-only
# keyword channel behind the old `/retrieve/keyword` (RT-3's plainto_tsquery
# + ts_rank, which ANDed every lexeme and returned zero hits for every real,
# sentence-shaped query) are GONE along with keyword_search/index_chunks_fts
# themselves. `/retrieve/keyword` is kept and repointed at bm25_search
# instead -- the Postgres implementation dies, but the capability starts
# working for the first time. Both routes 503 when Milvus is unconfigured,
# matching /retrieve/vector: with both channels sharing one VectorStore seam,
# there is nothing left to degrade to (supersedes RT-4 decision 2 -- a
# confident empty list is the failure this whole sub-project exists to
# correct).
# --------------------------------------------------------------------------


@router.post("/retrieve/keyword", response_model=KeywordSearchResultsView)
async def keyword_search_route(
    body: KeywordSearchRequest, session: SessionDep, store: StoreDep,
    vector_store: VectorStoreDep,
) -> KeywordSearchResultsView:
    if vector_store is None:
        raise HTTPException(
            status_code=503,
            detail=(
                "retrieve/keyword is not configured: missing vector_store "
                "(set FDI_MILVUS_URI -- BM25 is served by Milvus)"
            ),
        )
    service = RetrievalService(session=session, store=store, vector_store=vector_store)
    hits = await legacy_search(
        service, session=session, query=body.query, k=body.k,
        section_type=body.section_type, doc_key=body.doc_key, version=body.version,
        channels=("bm25",),
    )
    return KeywordSearchResultsView(results=[KeywordHitView(**h) for h in hits])


@router.post("/retrieve", response_model=HybridSearchResultsView)
async def hybrid_search_route(
    body: HybridSearchRequest,
    session: SessionDep,
    store: StoreDep,
    embedder: EmbedderDep,
    vector_store: VectorStoreDep,
) -> HybridSearchResultsView:
    missing = [
        name
        for name, svc in (("embedder", embedder), ("vector_store", vector_store))
        if svc is None
    ]
    if missing:
        raise HTTPException(
            status_code=503,
            detail=(
                f"retrieve is not configured: missing {', '.join(missing)} "
                "(set FDI_MILVUS_URI -- embeddings run locally via BGE and need no endpoint/key)"
            ),
        )
    assert embedder is not None
    assert vector_store is not None
    filters = {
        "section_type": body.filters.section_type if body.filters else None,
        "doc_key": body.filters.doc_key if body.filters else None,
        "version": body.filters.version if body.filters else None,
    }
    service = RetrievalService(
        session=session, store=store, embedder=embedder, vector_store=vector_store
    )
    results = await legacy_search(
        service, session=session, query=body.query, k=body.k,
        section_type=cast(str | None, filters["section_type"]),
        doc_key=cast(str | None, filters["doc_key"]),
        version=cast(int | None, filters["version"]),
    )
    return HybridSearchResultsView(
        results=[HybridSearchResultView.model_validate(r) for r in results]
    )


# --------------------------------------------------------------------------
# RT-5: graph retrieval -- neighbors / document structure / reading order.
# --------------------------------------------------------------------------


def _require_graph_store(graph_store: GraphStore | None) -> GraphStore:
    if graph_store is None:
        raise HTTPException(
            status_code=503,
            detail=(
                "graph retrieval is not configured: missing graph_store "
                "(set FDI_NEO4J_URI/FDI_NEO4J_PASSWORD)"
            ),
        )
    return graph_store


@router.post("/graph/neighbors", response_model=GraphNeighborsView)
async def graph_neighbors(
    body: GraphNeighborsRequest, session: SessionDep, store: StoreDep, graph_store: GraphStoreDep
) -> GraphNeighborsView:
    gs = _require_graph_store(graph_store)
    result = await neighbors_query(
        session=session, store=store, graph_store=gs, node_id=body.node_id
    )
    return GraphNeighborsView.model_validate(result)


@router.get("/documents/{doc_id}/graph/structure", response_model=DocumentStructureView)
async def document_structure_route(
    doc_id: str, session: SessionDep, store: StoreDep, graph_store: GraphStoreDep
) -> DocumentStructureView:
    gs = _require_graph_store(graph_store)
    if await RegistryRepository(session).get_document(doc_id) is None:
        raise HTTPException(status_code=404, detail=f"document {doc_id} not found")
    result = await document_structure_query(
        session=session, store=store, graph_store=gs, doc_id=doc_id
    )
    return DocumentStructureView.model_validate(result)


@router.get("/documents/{doc_id}/graph/reading-order", response_model=ReadingOrderView)
async def reading_order_route(
    doc_id: str, session: SessionDep, store: StoreDep, graph_store: GraphStoreDep
) -> ReadingOrderView:
    gs = _require_graph_store(graph_store)
    if await RegistryRepository(session).get_document(doc_id) is None:
        raise HTTPException(status_code=404, detail=f"document {doc_id} not found")
    result = await reading_order_query(
        session=session, store=store, graph_store=gs, doc_id=doc_id
    )
    return ReadingOrderView.model_validate(result)


# --------------------------------------------------------------------------
# RT-8: POST /ask -- the retrieval agent. Plans over TOOL_SCHEMAS (every
# RT-2..RT-7/SP-16 tool registered via fdi.pipeline.agent_tools), executes
# against the SAME injected services /retrieve, /graph/*, /entities/* use,
# and returns a cited answer. 503s ONLY when agent_client is unconfigured --
# an unconfigured embedder/vector_store/graph_store degrades tool-by-tool
# (design spec decision 10), not at the route.
# --------------------------------------------------------------------------


@router.post("/ask", status_code=status.HTTP_202_ACCEPTED, response_model=JobAccepted)
async def ask(
    body: AskRequest,
    session: SessionDep,
    agent_client: AgentClientDep,
    dispatcher: JobDispatcherDep,
    budget: AgentBudgetDep,
    graphs: AgentGraphsDep,
    limits: RateLimitsDep,
    response: Response,
    user_id: CurrentUserDep,
    correlation_id: CorrelationIdDep,
) -> JobAccepted:
    """Queue the agent (T5); poll GET /jobs/{id}, read /result.

    Since S6 the work is an Agent run (`ask` graph) on the agent runtime:
    the job and the run commit together, the run is what is dispatched, and
    the run moves the job to its terminal status with the same result body.
    The run itself is readable at /api/v1/agent-runs (its id is not in this
    202 -- the contract is unchanged; list your runs to find it)."""
    if agent_client is None:
        raise HTTPException(
            status_code=503,
            detail="ask is not configured: missing agent_client (set FDI_GPT_ENDPOINT/FDI_GPT_KEY)",
        )
    # S7: the supervisor (plan, research, verify, answer) serves /ask.
    spec = graphs[SUPERVISOR_GRAPH]

    async def enqueue(job_id: str) -> str:
        submitted = await AgentRunService.submit(
            session, spec, user_id=user_id, request=body.question,
            params=body.model_dump(exclude_none=True), base_budget=budget,
            correlation_id=correlation_id, api_job_id=job_id, spend_cap=limits.spend,
        )
        return submitted.outbox_id

    return await _submit_job(
        session, dispatcher, limits, response, user_id=user_id, kind="ask",
        params=body.model_dump(), correlation_id=correlation_id, enqueue=enqueue,
    )


# --------------------------------------------------------------------------
# SP-17: POST /extract/document -- schema-driven RAG field extraction,
# built on the retrieval layer (RT-1..RT-8). Reads FDI_EXTRACTION_SCHEMA_
# PATH, parses it (fdi.core.extractor.parse_field_specs, pure), resolves
# doc_key to its latest document version ONCE (doc_id/doc_key/version all
# thread into ExtractContext, so extract_field can scope hybrid_search by
# {doc_key, version} directly without a per-field DocumentRepository
# lookup), and answers every rag_extractable document_content field of the
# given module (or the whole schema when module is omitted) via
# fdi.pipeline.extractor.extract_document. 503s ONLY when extractor_client
# is unconfigured -- an unconfigured embedder/vector_store degrades each
# field's pool (fewer candidates), not the route (spec decision 10, same
# posture as /ask's tool-level degradation).
# --------------------------------------------------------------------------


@router.post(
    "/extract/document", status_code=status.HTTP_202_ACCEPTED, response_model=JobAccepted
)
async def extract_document_route(
    body: ExtractRequest,
    session: SessionDep,
    extractor_client: ExtractorClientDep,
    dispatcher: JobDispatcherDep,
    limits: RateLimitsDep,
    response: Response,
    user_id: CurrentUserDep,
    correlation_id: CorrelationIdDep,
) -> JobAccepted:
    """Queue schema-driven extraction (T5). 503/404/409 are still answered
    synchronously -- unconfigured client, unknown doc_key, pipeline not yet
    indexed -- so only work that can succeed becomes a job."""
    if extractor_client is None:
        raise HTTPException(
            status_code=503,
            detail=(
                "extract/document is not configured: missing extractor_client "
                "(set FDI_GPT_ENDPOINT/FDI_GPT_KEY)"
            ),
        )
    await _require_indexed(session, body.doc_key)
    return await _submit_job(
        session, dispatcher, limits, response, user_id=user_id, kind="extract",
        params=body.model_dump(), correlation_id=correlation_id,
    )


# --------------------------------------------------------------------------
# M4 (audit surface): POST /factsheet/document -- the self-explaining,
# self-validating Fact bundle. Runs the same extraction as /extract/document,
# then layers the pure derivation/validation/confidence/coverage engines
# (fdi.core.factsheet.document_factsheet) and an XBRL instance on top. `format`
# selects the payload: "json" (default) returns the full bundle; "xbrl" returns
# the XBRL instance document as application/xml.
# --------------------------------------------------------------------------


@router.post(
    "/factsheet/document", status_code=status.HTTP_202_ACCEPTED, response_model=JobAccepted
)
async def factsheet_document_route(
    body: ExtractRequest,
    session: SessionDep,
    extractor_client: ExtractorClientDep,
    dispatcher: JobDispatcherDep,
    limits: RateLimitsDep,
    response: Response,
    user_id: CurrentUserDep,
    correlation_id: CorrelationIdDep,
    fmt: str = Query(default="json", alias="format"),
) -> JobAccepted:
    """Queue a factsheet (T5). `format` is fixed at submit: the result is the
    JSON bundle, or -- for "xbrl" -- the instance document as application/xml."""
    if extractor_client is None:
        raise HTTPException(
            status_code=503,
            detail="factsheet is not configured: missing extractor_client",
        )
    await _require_indexed(session, body.doc_key)
    return await _submit_job(
        session, dispatcher, limits, response, user_id=user_id, kind="factsheet",
        params={**body.model_dump(), "format": fmt}, correlation_id=correlation_id,
    )


# --------------------------------------------------------------------------
# SP-19 (B5): the extraction schema is EDITABLE over HTTP.
#
# Writes persist to an object in the artifact bucket, never back to
# docs/architecture/field-extraction-schema.json: backend/Dockerfile COPYs
# that file into the image at build time, so an in-container write vanishes
# on the next `up` -- or succeeds and leaves each replica with a private
# schema. See fdi.pipeline.schema_store's module docstring. The on-disk file
# stays the immutable v3.1.0 seed. POST /extract/document reads through the
# same load_schema, so a PUT takes effect on the very next extraction.
# --------------------------------------------------------------------------


def _schema_counts(schema: Mapping[str, object]) -> tuple[int, int, int]:
    """(module_count, unit_count, field_count). field_count is what
    parse_field_specs ACTUALLY yields, not the schema's own `field_count`
    hints -- the number that matters is how many fields extraction will
    attempt, which is the number that silently went to zero when the schema
    moved to v3.1."""
    modules_raw = schema.get("modules")
    modules = [m for m in modules_raw if isinstance(m, Mapping)] if isinstance(
        modules_raw, list
    ) else []
    unit_count = 0
    for m in modules:
        units = m.get("retrieval_units")
        if isinstance(units, list):
            unit_count += sum(1 for u in units if isinstance(u, Mapping))
    return len(modules), unit_count, len(parse_field_specs(schema))


def _schema_view(schema: Mapping[str, object], source: str) -> SchemaView:
    version = schema.get("version")
    module_count, unit_count, field_count = _schema_counts(schema)
    return SchemaView(
        version=version if isinstance(version, str) else "",
        source=source,
        module_count=module_count,
        unit_count=unit_count,
        field_count=field_count,
        schema_document=dict(schema),
    )


@router.get("/schema", response_model=SchemaView)
async def get_schema(store: StoreDep, schema_path: ExtractionSchemaPathDep) -> SchemaView:
    """The current field-extraction schema document, whole.

    Read-through: the artifact bucket's copy if one has been saved, else the
    on-disk seed. This route never writes -- a GET that seeded the bucket
    would make the first read of a fresh environment a mutation, and two
    concurrent cold reads a race.
    """
    schema, source = await load_schema(store=store, seed_path=schema_path)
    return _schema_view(schema, source)


@router.put("/schema", response_model=SchemaView)
async def put_schema(
    body: SchemaWriteRequest, store: StoreDep, schema_path: ExtractionSchemaPathDep
) -> SchemaView:
    """Replace the schema. Validated, version-stamped, and concurrency-checked.

    `base_version` must equal the CURRENT document's version or the write is
    refused 409 with both versions named -- two people editing the same
    schema in two browser tabs must not silently clobber each other, and the
    loser needs to know what it should have been based on.

    The new version is stamped SERVER-side by bumping the patch component
    (3.1.0 -> 3.1.1); any `version` inside the submitted document is
    overwritten. A client-chosen version is a second thing to validate and to
    disagree about, and a monotonic patch bump is exactly what an edit-in-a-UI
    produces.

    A document that fails structural validation is refused 422 with one
    JSON-path-prefixed error per problem, and NOTHING is written: a saved
    schema that parses to zero fields would turn POST /extract/document into
    a silent no-op with a 200 response, which is the precise failure this
    endpoint's own program exists to have fixed once already.
    """
    current, _source = await load_schema(store=store, seed_path=schema_path)
    current_version = current.get("version")
    current_version_str = current_version if isinstance(current_version, str) else ""
    if body.base_version != current_version_str:
        raise HTTPException(
            status_code=409,
            detail=(
                f"schema was modified: base_version {body.base_version!r} is not the "
                f"current version {current_version_str!r} -- re-read GET /schema and reapply"
            ),
        )

    errors = validate_extraction_schema(body.schema_document)
    if errors:
        raise HTTPException(
            status_code=422, detail={"message": "schema is invalid", "errors": errors}
        )

    new_doc = dict(body.schema_document)
    new_doc["version"] = bump_patch_version(current_version_str)
    await save_schema(store=store, doc=new_doc)
    log.info(
        "schema.updated",
        base_version=body.base_version,
        version=new_doc["version"],
        field_count=len(parse_field_specs(new_doc)),
    )
    return _schema_view(new_doc, "store")


@router.post("/schema/validate", response_model=SchemaValidationView)
async def validate_schema_route(body: SchemaValidateRequest) -> SchemaValidationView:
    """Dry-run the PUT gate. Touches no storage, so a UI can validate on every
    keystroke without a write path anywhere near it."""
    errors = validate_extraction_schema(body.schema_document)
    module_count, unit_count, field_count = _schema_counts(body.schema_document)
    return SchemaValidationView(
        valid=not errors,
        errors=errors,
        module_count=module_count,
        unit_count=unit_count,
        field_count=field_count,
    )


@router.get("/analytics", response_model=AnalyticsView)
async def analytics(session: SessionDep, vector_store: VectorStoreDep) -> AnalyticsView:
    """Corpus totals and per-stage pipeline throughput, over everything.

    Deliberately unpaginated and unfiltered: the screen that reads this
    answers "how big is the corpus and where is the pipeline stuck", and
    both questions are about the whole of it. Three aggregate queries, no
    per-document work -- see `DocumentRepository.corpus_totals` and
    `RegistryRepository.stage_throughput` for why each is one round trip.

    An empty corpus is a 200 with zeros and an empty `stages` list, not a
    404: "no documents yet" is the answer to the question, not an absence of
    the resource, and the UI renders it as an empty state.

    `chunk_count` comes from the injected `VectorStore` (RT-9: the Postgres
    `chunk` table is gone; Milvus is now the only place a chunk count
    lives), NOT from `DocumentRepository.corpus_totals` any more. An
    unconfigured `vector_store` reports 0, deliberately -- this route keeps
    its own "empty corpus is a 200 with zeros" contract even when Milvus is
    down, unlike /search or /retrieve/*, which 503 outright.
    """
    totals = await DocumentRepository(session).corpus_totals()
    registry = RegistryRepository(session)
    stages = await registry.stage_throughput()
    outcomes = await registry.document_outcome_counts()
    chunk_count = vector_store.count() if vector_store is not None else 0

    settings = get_settings()
    corpus_costs = await registry.corpus_cost_totals()
    stage_costs = await registry.stage_cost_totals()
    total_cost_inr = ocr_cost_inr(
        corpus_costs["ocr_page_count"], settings.ocr_cost_per_page_inr
    ) + llm_cost_inr(
        corpus_costs["llm_input_tokens"], corpus_costs["llm_output_tokens"],
        input_usd_per_mtok=settings.llm_input_cost_per_mtok_usd,
        output_usd_per_mtok=settings.llm_output_cost_per_mtok_usd,
        usd_to_inr=settings.usd_to_inr_rate,
    )

    def _stage_cost_inr(name: str) -> float:
        t = stage_costs.get(name)
        if t is None:
            return 0.0
        return ocr_cost_inr(
            t["ocr_page_count"], settings.ocr_cost_per_page_inr
        ) + llm_cost_inr(
            t["llm_input_tokens"], t["llm_output_tokens"],
            input_usd_per_mtok=settings.llm_input_cost_per_mtok_usd,
            output_usd_per_mtok=settings.llm_output_cost_per_mtok_usd,
            usd_to_inr=settings.usd_to_inr_rate,
        )

    return AnalyticsView(
        corpus=CorpusTotalsView(
            document_count=totals["document_count"],
            doc_key_count=totals["doc_key_count"],
            total_bytes=totals["total_bytes"],
            latest_ingested_at=totals["latest_ingested_at"],
        ),
        stages=[
            StageThroughputView(
                name=s["name"],
                done=s["done"],
                running=s["running"],
                queued=s["queued"],
                failed=s["failed"],
                median_seconds=s["median_seconds"],
                cost_inr=_stage_cost_inr(s["name"]),
            )
            for s in stages
        ],
        documents_complete=outcomes["complete"],
        documents_failed=outcomes["failed"],
        chunk_count=chunk_count,
        total_cost_inr=total_cost_inr,
    )


@router.get("/costing", response_model=CorpusCostView)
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

    by_source = [_priced_source(r, settings) for r in await registry.corpus_cost_by_source()]

    by_document = sorted(
        (
            DocumentCostSummaryView(
                doc_id=d["doc_id"], doc_key=d["doc_key"], filename=d["filename"],
                total_cost_inr=(
                    ocr_cost_inr(d["ocr_page_count"], settings.ocr_cost_per_page_inr)
                    + llm_cost_inr(
                        d["llm_input_tokens"], d["llm_output_tokens"],
                        input_usd_per_mtok=settings.llm_input_cost_per_mtok_usd,
                        output_usd_per_mtok=settings.llm_output_cost_per_mtok_usd,
                        usd_to_inr=settings.usd_to_inr_rate,
                    )
                ),
            )
            for d in await registry.corpus_cost_by_document()
        ),
        key=lambda v: v.total_cost_inr,
        reverse=True,
    )

    return CorpusCostView(
        total_cost_inr=sum(r.cost_inr for r in by_source),
        by_source=by_source,
        by_document=by_document,
    )
