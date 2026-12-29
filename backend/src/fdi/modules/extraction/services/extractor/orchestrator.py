"""The engine's entry points: `extract_fields` plans, reuses fresh reads and
reads only the stale Fields unit by unit; `extract_document` runs the configured
schema document through it; and the `extract` / `factsheet` API jobs with
their submit-time check. Cut out of the extractor module; bodies
verbatim."""

import hashlib
import json
import uuid
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

import structlog
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from fdi.infrastructure.storage.artifact_store import ArtifactStore
from fdi.modules.documents import DocumentRepository, RegistryRepository
from fdi.modules.documents.domain.basis import resolve_effective_basis
from fdi.modules.documents.domain.keys import extraction_key, output_hash
from fdi.modules.documents.models import Document
from fdi.modules.extraction.domain.extractor import (
    EXTRACT_UNIT_PROMPT,
    EXTRACTION_RECORD_VERSION,
    FieldSpec,
    build_extraction_record,
    group_fields_by_unit,
    parse_field_specs,
    prompt_text_version,
    prompt_version,
)
from fdi.modules.extraction.domain.plan import (
    EngineVersions,
    PlanItem,
    PlannedField,
    StoredRead,
    cache_key,
    plan_extraction,
    summarize,
)
from fdi.modules.extraction.models import FieldRead
from fdi.modules.extraction.repository import ExtractionRepository
from fdi.modules.extraction.services.extractor.batching import (
    attach_regions,
    basis_artifact_for,
    note_map_for,
    read_chunks_for,
    read_latest_artifact,
    read_unit,
)
from fdi.modules.extraction.services.extractor.prompting import ExtractContext, ExtractorClient
from fdi.modules.extraction.services.schema_store import load_schema
from fdi.modules.facts.domain.factsheet import document_factsheet
from fdi.modules.facts.domain.fog.notes import NoteMap
from fdi.modules.facts.domain.xbrl import calculation_arcs, export_instance
from fdi.modules.jobs import JobHandlerRegistry, JobRef, JobRejected
from fdi.modules.retrieval import EmbeddingClient, VectorStore
from fdi.shared.llm.call import Operation

if TYPE_CHECKING:
    from fdi.modules.llmops import LlmRegistry, PinnedVersions

log = structlog.get_logger(__name__)


# ---------------------------------------------------------------------------
# The engine's one entry point (S3): extract these Fields from this Report.
#
# `extract_fields` plans (fdi.modules.extraction.domain.plan -- the only place staleness
# is decided), reuses every fresh read, reads ONLY the stale Fields (one
# retrieval per group, and as few calls as `domain.batches` allows, carrying
# just those Fields), and stores the answers of each call before the next one
# starts -- so a crashed run keeps what it paid for, and its redelivery reuses
# it instead of paying twice.
# ---------------------------------------------------------------------------

RETRIEVAL_CONFIG_VERSION = "1"
"""Bump when pooling, filtering, reranking, note-follow or table rendering
changes what context a group's call receives: every read becomes stale
(ADR-0004). Field-independent prompt wording is versioned automatically
(`fdi.modules.extraction.domain.extractor.prompt_version`)."""


def engine_versions(client: ExtractorClient,
                    pinned: "PinnedVersions | None" = None) -> EngineVersions:
    """The engine half of every read's cache key, for `client` -- or, when a
    run pinned its versions (registry R2), for the pinned `extract_unit`
    prompt and `extract.field` model: the same hash of the prompt's text and
    the deployment the calls go to, so a new live version makes every read
    stale while the seeded versions keep today's key."""
    choice = pinned.model(Operation.EXTRACT_FIELD) if pinned is not None else None
    if choice is not None:
        model: object = choice.deployment
    else:
        model = getattr(client, "model_id", None)
    return EngineVersions(
        prompt_version=prompt_version() if pinned is None
        else prompt_text_version(pinned.prompt_or(EXTRACT_UNIT_PROMPT).text),
        retrieval_version=RETRIEVAL_CONFIG_VERSION,
        model=model if isinstance(model, str) and model else type(client).__name__,
    )


@dataclass(frozen=True)
class EngineField:
    """One Field as the engine reads it: identity, definition hash and the
    retrieval/prompt spec built from its definition."""

    field_id: str
    definition_hash: str
    spec: FieldSpec


@dataclass(frozen=True)
class FieldResult:
    """What `extract_fields` produced for one Field: the live read it now
    points at, whether it was reused or read now, and why (plan reason)."""

    field_id: str
    read: FieldRead
    action: str
    reason: str


CALL_ROUND = "call_round"
"""In a read's provenance: which round of calls settled the Field (1 is the
first call, 2 the first follow-up), so a run can say how often it asked."""


def _read_status(record: Mapping[str, object], error: str | None) -> str:
    if error is not None:
        return "failed"
    value = record.get("value")
    if value is None:
        return "not_found"
    if isinstance(value, Mapping) and value and all(v is None for v in value.values()):
        return "not_found"
    return "extracted"


def _confidence(record: Mapping[str, object]) -> float | None:
    c = record.get("confidence")
    return float(c) if isinstance(c, int | float) and not isinstance(c, bool) else None


async def extract_fields(
    *,
    ctx: ExtractContext,
    fields: Sequence[EngineField],
    client: ExtractorClient,
    forced: Collection[str] = (),
    run_id: str | None = None,
) -> list[FieldResult]:
    """Extract `fields` from the Report `ctx` names; one result per Field in
    input order (a repeated Field id is answered once per occurrence).

    Fresh reads are reused at no cost. Stale ones are read now and stored as
    immutable `field_read` rows (committed call by call); a failed read is
    stored too, as `failed`, so the next run retries it. `forced` Field ids
    are read again even when fresh; their previous read is kept, superseded
    -- unless the new one failed: then the previous read stays live and the
    failed one is only history. Raises `LeaseLost` when `ctx.still_ours` does.
    Never raises for a retrieval or model failure -- those become `failed`
    reads; database errors propagate (nothing could be stored anyway).
    Derived Fields are refused: they are computed when shown, never read."""
    derived = [f.field_id for f in fields if f.spec.origin == "derived"]
    if derived:
        raise ValueError(f"extract_fields was given derived Fields: {derived[:5]}")
    engine = engine_versions(client, ctx.pinned)
    unique: dict[str, EngineField] = {}
    for f in fields:
        unique.setdefault(f.field_id, f)
    repo = ExtractionRepository(ctx.session)
    stored = await repo.live_reads([ctx.doc_id], list(unique))
    plan = plan_extraction(
        fields=[PlannedField(f.field_id, f.definition_hash, f.spec.origin)
                for f in unique.values()],
        doc_ids=[ctx.doc_id],
        reads=[_stored_read(r) for r in stored],
        engine=engine,
        forced=forced,
    )
    by_id = {r.id: r for r in stored}
    results: dict[str, FieldResult] = {}
    for item in plan.reused():
        results[item.field_id] = FieldResult(
            item.field_id, by_id[str(item.read_id)], "reuse", item.reason
        )
    stale = {i.field_id: i for i in plan.to_extract()}
    if stale:
        log.info("extractor.plan", doc_id=ctx.doc_id, reused=len(results),
                 extract=len(stale), reasons=dict(summarize(plan)))
        new_ids = await _read_stale(
            ctx=ctx, repo=repo, fields=[unique[fid] for fid in stale], plan=stale,
            client=client, engine=engine, run_id=run_id,
        )
        # A rollback while reading (a failed search or usage insert) expires
        # every instance in the session, including the reused reads loaded
        # before the loop; touching them would lazy-load under asyncio. Load
        # every read by id, once, at the end (reused ids come from the plan,
        # never from those rows).
        reused_ids = {i.field_id: str(i.read_id) for i in plan.reused()}
        rows = await repo.reads_by_ids([*reused_ids.values(), *new_ids.values()])
        for fid, rid in reused_ids.items():
            results[fid] = FieldResult(fid, rows[rid], "reuse", "fresh")
        for fid, rid in new_ids.items():
            results[fid] = FieldResult(fid, rows[rid], "extract", stale[fid].reason)
    return [results[f.field_id] for f in fields]


def _stored_read(r: FieldRead) -> StoredRead:
    return StoredRead(
        read_id=r.id, doc_id=r.doc_id, field_id=r.field_id,
        definition_hash=r.definition_hash, prompt_version=r.prompt_version,
        retrieval_version=r.retrieval_version, model=r.model, status=r.status,
    )


async def _read_stale(
    *,
    ctx: ExtractContext,
    repo: ExtractionRepository,
    fields: Sequence[EngineField],
    plan: Mapping[str, PlanItem],
    client: ExtractorClient,
    engine: EngineVersions,
    run_id: str | None,
) -> dict[str, str]:
    """Read `fields` and store every read; the read id per Field id."""
    provenance = await read_latest_artifact(ctx, "provenance")
    structure = await read_latest_artifact(ctx, "structure")
    basis_artifact = await basis_artifact_for(ctx)
    units = group_fields_by_unit([f.spec for f in fields])
    preferred = units[0].basis_preference if units else "standalone"
    effective_basis = resolve_effective_basis(basis_artifact, preferred)
    chunks = list(await read_chunks_for(ctx))
    note_maps: dict[str, NoteMap | None] = {}
    by_spec = {id(f.spec): f for f in fields}
    stored: dict[str, str] = {}
    for unit in units:
        preference = effective_basis or unit.basis_preference
        if preference not in note_maps:
            note_maps[preference] = await note_map_for(
                ctx, basis_artifact=basis_artifact, preference=preference
            )
        async for read in read_unit(
            ctx=ctx, unit=unit, client=client, basis_artifact=basis_artifact,
            structure=structure, note_map=note_maps[preference], chunks=chunks,
            effective_basis=effective_basis,
        ):
            for spec, record in zip(read.fields, read.records, strict=True):
                f = by_spec[id(spec)]
                record = attach_regions(record, spec, doc_id=ctx.doc_id,
                                        provenance=provenance, structure=structure)
                source = record.get("source")
                provenance_row = dict(source) if isinstance(source, Mapping) else {}
                if read.call_round:
                    provenance_row[CALL_ROUND] = read.call_round
                stored[f.field_id] = await repo.store_read({
                    "doc_id": ctx.doc_id, "field_id": f.field_id,
                    "cache_key": cache_key(f.field_id, f.definition_hash, engine),
                    "definition_hash": f.definition_hash,
                    "prompt_version": engine.prompt_version,
                    "retrieval_version": engine.retrieval_version, "model": engine.model,
                    "status": _read_status(record, read.error),
                    "value": None if read.error is not None else record.get("value"),
                    "confidence": None if read.error is not None else _confidence(record),
                    "basis": preference,
                    "provenance": provenance_row,
                    "answered": bool(record.get("answered", read.asked)),
                    "error": read.error, "run_id": run_id,
                }, reread=plan[f.field_id].reason in ("forced", "previously_failed"))
            await ctx.session.commit()
    return stored


# ---------------------------------------------------------------------------
# POST /extract/document: the configured schema document through the engine.
# ---------------------------------------------------------------------------

# Identity of a Field of the configured schema DOCUMENT (not a stored
# Extraction schema): derived from its path, so the same document Field keeps
# its cached reads across requests. Never change it.
_DOCUMENT_FIELD_NAMESPACE = uuid.UUID("9d1c7b52-0e4f-4a77-8a51-3c6f0b8e2d94")


def document_engine_field(spec: FieldSpec) -> EngineField:
    """An `EngineField` for a Field of the configured schema document."""
    identity = spec.field_path or f"{spec.unit_id}/{spec.field_name}"
    body = json.dumps(
        {
            "name": spec.field_name, "data_type": spec.data_type,
            "query": spec.retrieval_query, "keywords": list(spec.keywords),
            "prompt": spec.extraction_prompt, "enum": list(spec.enum_values or ()),
            "unit": [spec.unit_id, spec.unit_title, spec.basis_preference,
                     list(spec.locator_keywords)],
            "periods": list(spec.periods), "tag": spec.tag,
            "note_aliases": list(spec.note_aliases),
        },
        sort_keys=True, ensure_ascii=False,
    )
    return EngineField(
        field_id=str(uuid.uuid5(_DOCUMENT_FIELD_NAMESPACE, identity)),
        definition_hash=hashlib.sha256(body.encode("utf-8")).hexdigest(),
        spec=spec,
    )


def read_record(spec: FieldSpec, read: FieldRead) -> dict[str, object]:
    """A stored read in the output_contract record shape the extraction
    record and `/extract/document` have always carried."""
    source = dict(read.provenance) if isinstance(read.provenance, Mapping) else {}
    source.pop(CALL_ROUND, None)
    source.setdefault("page", None)
    source.setdefault("snippet", None)
    source.setdefault("evidence_ids", [])
    source.setdefault("bounding_regions", {"current": [], "prior": []})
    return {
        "field_name": spec.field_name, "tag": spec.tag, "origin": spec.origin,
        "value": read.value, "source": source,
        "confidence": read.confidence if read.confidence is not None else 0.0,
        "answered": read.answered,
    }


async def extract_document(
    *,
    ctx: ExtractContext,
    fields: Sequence[FieldSpec],
    client: ExtractorClient,
    force: bool = False,
) -> dict[str, object]:
    """Extract every Field of a schema DOCUMENT (the configured one, for
    `POST /extract/document` and the factsheet) through `extract_fields`, in
    the caller's field order. Response shape unchanged.

    Cached per Field, not per document: a later request for the same document
    Fields is served from the stored reads with no model call, adding one
    Field reads only that Field, and rewording a Field re-reads only it. The
    old cache was keyed by a hash of Field NAMES, so it did the opposite on
    both counts. `force` reads every Field again.

    The extraction record is still written to the artifact store for the
    readers that load it (`score_pipeline.py`); it is no longer read back as
    a cache."""
    engine_fields = [document_engine_field(f) for f in fields]
    results = await extract_fields(
        ctx=ctx, fields=engine_fields, client=client,
        forced=[f.field_id for f in engine_fields] if force else (),
    )
    records = [read_record(f, r.read) for f, r in zip(fields, results, strict=True)]
    record = build_extraction_record(
        doc_id=ctx.doc_id, doc_key=ctx.doc_key, version=ctx.version, results=records,
    )
    key = await _persist_extraction(ctx=ctx, fields=fields, record=record)
    return {
        "schema_version": 1, "doc_id": ctx.doc_id,
        "field_count": len(records), "fields": records,
        "extraction_key": key,
    }


async def _persist_extraction(
    *, ctx: ExtractContext, fields: Sequence[FieldSpec], record: Mapping[str, object]
) -> str | None:
    """Write the extraction record to the artifact store; return its key, or
    None if the write failed.

    Guarded like every other I/O step in this module (decision 10): a document
    whose extraction SUCCEEDED must still be returned to the caller when the
    object store is merely unreachable. Losing the durable copy is a
    degradation to log, not a reason to discard 200 fields the LLM already
    paid for."""
    schema_hash = output_hash([f.field_path or f.field_name for f in fields])
    key = extraction_key(ctx.doc_id, EXTRACTION_RECORD_VERSION, schema_hash)
    try:
        await ctx.store.put_json(key, record)
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "extractor.persist_failed",
            doc_id=ctx.doc_id, key=key, error=str(exc),
        )
        return None
    log.info(
        "extractor.persisted",
        doc_id=ctx.doc_id, key=key,
        field_count=record.get("field_count"),
        non_null_count=record.get("non_null_count"),
    )
    return key


# --------------------------------------------------------------------------
# The `extract` and `factsheet` API jobs (T5, R3.2: registered with the
# generic job runner) and their submit-time check.
# --------------------------------------------------------------------------


class DocumentNotFound(JobRejected):
    pass


class DocumentNotIndexed(JobRejected):
    pass


async def indexed_document(session: AsyncSession, doc_key: str) -> Document:
    """The latest version of `doc_key`, provided its pipeline reached `index`.

    Until `index` is done, Milvus holds nothing searchable for the document,
    so extraction would quietly answer null for every field -- refusing is the
    only honest response. Shared by the submit-time check and the runner (a
    document can be deleted, or reprocessed, between the two).
    """
    versions = await DocumentRepository(session).list_by_doc_key(doc_key)
    if not versions:
        raise DocumentNotFound(f"no documents for doc_key {doc_key!r}")
    doc = versions[-1]  # ordered by version ascending -> last is latest
    if doc.version is None:
        # Intake always sets a version; a NULL here is corrupt state, not a 4xx.
        raise RuntimeError(f"document {doc.id} has no version")
    index_run = await RegistryRepository(session).latest_run(doc.id, "index")
    if index_run is None or index_run.status != "done":
        raise DocumentNotIndexed(
            "this document's pipeline has not finished indexing yet -- "
            "retrieval would find nothing. Wait for all stages to complete, "
            "then try again"
        )
    return doc


class ExtractJobServices(Protocol):
    """The slice of a job's services an `extract` or `factsheet` job reads."""

    @property
    def session_factory(self) -> "async_sessionmaker[AsyncSession]": ...
    @property
    def store(self) -> ArtifactStore: ...
    @property
    def embedder(self) -> EmbeddingClient | None: ...
    @property
    def vector_store(self) -> VectorStore | None: ...
    @property
    def extractor_client(self) -> ExtractorClient | None: ...
    @property
    def extraction_schema_path(self) -> str: ...
    # Registry R2: pins the prompt and model versions; None reads with the
    # in-code prompts and the client's model.
    @property
    def llm_registry(self) -> "LlmRegistry | None": ...


async def _extract_records(
    params: dict[str, object],
    services: ExtractJobServices,
    ref: JobRef,
    *,
    whole_schema: bool,
) -> tuple[dict[str, object], dict[str, object]]:
    """(the schema, extract_document's result) -- shared by extract and factsheet."""
    if services.extractor_client is None:
        raise JobRejected("extraction is not configured: missing extractor_client")
    doc_key = str(params["doc_key"])
    module = params.get("module")
    # Registry R2: pin the prompt and model versions once, as an Extraction
    # run does; no registry reads with the in-code prompts and client model.
    pinned = await services.llm_registry.pin() if services.llm_registry is not None else None
    async with services.session_factory() as s:
        doc = await indexed_document(s, doc_key)
        assert doc.version is not None  # indexed_document guarantees it
        schema, _source = await load_schema(
            store=services.store, seed_path=services.extraction_schema_path
        )
        fields = parse_field_specs(
            schema, None if whole_schema or not isinstance(module, str) else module
        )
        ctx = ExtractContext(
            session=s, store=services.store, embedder=services.embedder,
            vector_store=services.vector_store, doc_id=doc.id, doc_key=doc_key,
            version=doc.version, correlation_id=ref.correlation_id, api_job_id=ref.job_id,
            pinned=pinned,
            still_ours=ref.check_lease,
        )
        result = await extract_document(
            ctx=ctx, fields=fields, client=services.extractor_client,
            force=bool(params.get("force", False)),
        )
        # usage rows only flush; the extraction record itself is in the store.
        await s.commit()
    return schema, result


async def _extract(params: dict[str, object], services: ExtractJobServices,
                   ref: JobRef) -> object:
    _schema, result = await _extract_records(params, services, ref, whole_schema=False)
    return {"doc_key": params["doc_key"], "module": params.get("module"), **result}


async def _factsheet(params: dict[str, object], services: ExtractJobServices,
                     ref: JobRef) -> object:
    schema, result = await _extract_records(params, services, ref, whole_schema=True)
    records = result.get("fields")
    bundle = document_factsheet(schema, records if isinstance(records, list) else [])
    doc_key = str(params["doc_key"])
    if params.get("format") == "xbrl":
        facts = bundle.get("facts")
        return export_instance(
            facts if isinstance(facts, dict) else {}, entity=f"urn:fdi:{doc_key}"
        )
    derived = bundle.get("derived")
    bundle["calculation_arcs"] = calculation_arcs(derived if isinstance(derived, dict) else {})
    bundle["doc_key"] = doc_key
    return bundle


def register_job_handlers(registry: JobHandlerRegistry) -> None:
    registry.register("extract", _extract)
    registry.register("factsheet", _factsheet)
