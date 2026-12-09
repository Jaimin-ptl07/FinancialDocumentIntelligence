"""Extraction's unversioned routes over the configured schema DOCUMENT (not a
stored Extraction schema): `POST /extract/document` and `POST /factsheet/document`
queue a job; `GET`/`PUT /schema` and `POST /schema/validate` read and edit the
document. Cut out of `fdi.api.routes` (Task 13); `fdi.api.app` includes `router`
right after `/ask` (research's ask router since Task 17), where these routes sat, so
the route table keeps its order."""

from collections.abc import Mapping

import structlog
from fastapi import APIRouter, HTTPException, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.infrastructure.db.engine import SessionDep
from fdi.modules.documents import StoreDep
from fdi.modules.documents.domain.schema import bump_patch_version, validate_extraction_schema
from fdi.modules.extraction.dependencies import ExtractionSchemaPathDep, ExtractorClientDep
from fdi.modules.extraction.domain.extractor import parse_field_specs
from fdi.modules.extraction.schemas import (
    ExtractRequest,
    SchemaValidateRequest,
    SchemaValidationView,
    SchemaView,
    SchemaWriteRequest,
)
from fdi.modules.extraction.services.extractor.orchestrator import (
    DocumentNotFound,
    DocumentNotIndexed,
    indexed_document,
)
from fdi.modules.extraction.services.schema_store import load_schema, save_schema
from fdi.modules.identity import CurrentUserDep
from fdi.modules.jobs import JobAccepted, JobDispatcherDep, RateLimitsDep
from fdi.modules.jobs import submit_job as _submit_job
from fdi.observability.correlation import CorrelationIdDep

log = structlog.get_logger(__name__)

router = APIRouter()


async def _require_indexed(session: AsyncSession, doc_key: str) -> None:
    """Submit-time 404/409, so a request that can never succeed is refused
    now instead of queueing a job that will only fail."""
    try:
        await indexed_document(session, doc_key)
    except DocumentNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except DocumentNotIndexed as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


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
