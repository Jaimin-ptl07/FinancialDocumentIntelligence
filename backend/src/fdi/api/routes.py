"""HTTP surface."""

import contextlib
from collections.abc import Awaitable, Callable, Mapping

import sqlalchemy
import structlog
from fastapi import (
    APIRouter,
    HTTPException,
    Query,
    Response,
    status,
)
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.api.agents_deps import AgentBudgetDep, AgentClientDep, AgentGraphsDep
from fdi.api.evaluation_deps import CandidatesDep
from fdi.api.schemas import (
    AskRequest,
    EvalRequest,
    ExtractRequest,
    LeaderboardEntry,
    LeaderboardView,
    ReadyView,
    SchemaValidateRequest,
    SchemaValidationView,
    SchemaView,
    SchemaWriteRequest,
)
from fdi.infrastructure.broker.health import check_broker
from fdi.infrastructure.db.engine import SessionDep
from fdi.modules.documents import StoreDep
from fdi.modules.documents.domain.schema import bump_patch_version, validate_extraction_schema
from fdi.modules.extraction.dependencies import ExtractionSchemaPathDep, ExtractorClientDep
from fdi.modules.extraction.domain.extractor import parse_field_specs
from fdi.modules.extraction.services.extractor import (
    DocumentNotFound,
    DocumentNotIndexed,
    indexed_document,
)
from fdi.modules.extraction.services.schema_store import load_schema, save_schema
from fdi.modules.identity import CurrentUserDep
from fdi.modules.jobs import (
    JobAccepted,
    JobDispatcherDep,
    RateLimitsDep,
)
from fdi.modules.jobs import submit_job as _submit_job
from fdi.observability.correlation import CorrelationIdDep
from fdi.pipeline.agent_runs import AgentRunService
from fdi.pipeline.supervisor import SUPERVISOR_GRAPH
from fdi.platform.config import get_settings
from fdi.platform.db.repository import EvalRepository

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
# The protected routes were one router, interleaved with documents', companies' and
# retrieval's routes (Tasks 10, 11, 14). app.py includes, in order: documents'
# `ping_router` (/ping-job), jobs' `GET /jobs`, the app-level job status/result routes
# (`fdi.api.routers.job_results`), documents' `staleness_router`, then
# `eval_router` (/eval, the leaderboard), documents' `intake_router`, companies'
# erase router (DELETE /documents/{id}), documents' `router`, retrieval's
# `search_router` (/search, /retrieve/vector), companies' entities router (POST
# /entities/resolve), retrieval's `rt_router` (/entities/{doc_key}/timeline ..
# /documents/{doc_id}/graph/reading-order), then `router` (/ask .. /schema/validate),
# the app-level `/analytics` (`fdi.api.routers.analytics`), then documents'
# `costing_router` -- the order the single router registered them in. All are
# gated by the same include-site dependency.
eval_router = APIRouter()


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


async def _require_indexed(session: AsyncSession, doc_key: str) -> None:
    """Submit-time 404/409, so a request that can never succeed is refused
    now instead of queueing a job that will only fail."""
    try:
        await indexed_document(session, doc_key)
    except DocumentNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except DocumentNotIndexed as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@eval_router.post("/eval", status_code=status.HTTP_202_ACCEPTED, response_model=JobAccepted)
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


@eval_router.get("/datasets/{name}/leaderboard", response_model=LeaderboardView)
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
# PATH, parses it (fdi.modules.extraction.domain.extractor.parse_field_specs, pure), resolves
# doc_key to its latest document version ONCE (doc_id/doc_key/version all
# thread into ExtractContext, so extract_field can scope hybrid_search by
# {doc_key, version} directly without a per-field DocumentRepository
# lookup), and answers every rag_extractable document_content field of the
# given module (or the whole schema when module is omitted) via
# fdi.modules.extraction.services.extractor.extract_document. 503s ONLY when extractor_client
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
# (fdi.modules.facts.domain.factsheet.document_factsheet) and an XBRL instance on top. `format`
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
# schema. See fdi.modules.extraction.services.schema_store's module docstring. The on-disk file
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
