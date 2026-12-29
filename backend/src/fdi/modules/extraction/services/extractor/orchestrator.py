"""The engine's entry point: `extract_fields` plans, reuses fresh reads and
reads only the stale Fields unit by unit. Cut out of the extractor module; bodies
verbatim."""

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

import structlog

from fdi.modules.documents.domain.basis import resolve_effective_basis
from fdi.modules.extraction.domain.extractor import (
    EXTRACT_UNIT_PROMPT,
    FieldSpec,
    group_fields_by_unit,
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
from fdi.modules.facts.domain.fog.notes import NoteMap
from fdi.shared.llm.call import Operation

if TYPE_CHECKING:
    from fdi.modules.llmops import PinnedVersions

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
