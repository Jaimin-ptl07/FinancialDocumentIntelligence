"""One Retrieval Unit's read: pool its context once through the Retrieval
service's hybrid path, scope it (candidate, basis and note-follow filters),
rerank, render table cards, and ask the model for the unit's Fields in as few
calls as their number allows, asking again for the ones a reply leaves out
("Retrieve-once, extract-many"); plus the per-document artifacts a read uses
(basis, structure, chunks, note map). Cut out of the extractor module."""

import contextlib
import re
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass, replace

import structlog

from fdi.infrastructure.llm.model_policy import ModelCallFailed
from fdi.modules.documents import RegistryRepository
from fdi.modules.documents.domain.basis import page_basis
from fdi.modules.documents.domain.provenance import resolve_evidence_regions, resolve_field_regions
from fdi.modules.documents.domain.table_render import render_table_markdown, repair_headers
from fdi.modules.extraction.domain.batches import call_limits_of, split_fields
from fdi.modules.extraction.domain.extractor import (
    EXTRACT_FIELD_PROMPT,
    EXTRACT_UNIT_PROMPT,
    Candidate,
    FieldSpec,
    UnitSpec,
    assemble_result,
    assemble_unit_results,
    build_extraction_messages,
    build_unit_messages,
    filter_candidates,
    rerank_candidates,
    unit_needs_tables,
    unit_top_k,
)
from fdi.modules.extraction.services.extractor.prompting import (
    ExtractContext,
    ExtractorClient,
    bill_call,
    call_client,
    pinned_call,
)
from fdi.modules.facts.domain.evidence import Basis, Evidence, RetrievalPath
from fdi.modules.facts.domain.fog.notes import (
    NoteMap,
    basis_bounds,
    build_note_map,
    find_statement_pages,
)
from fdi.modules.facts.domain.fog.statements import STATEMENT_ANCHORS, find_statement_tables
from fdi.modules.retrieval import RetrievalRequest, RetrievalService, Scope, read_chunks
from fdi.shared.llm.pricing import LlmCallUsage

log = structlog.get_logger(__name__)


_POOL_K = 60
_EXTRACT_TOP_K = 20

# The pool is over-fetched RELATIVE to top_k, not fixed. The filters run
# BETWEEN pooling and reranking, so a fixed 60 against an adaptive top_k of up
# to 60 would leave large units (RU_BS) with fewer post-filter candidates than
# top_k -- strictly less context than the harness supplied, a silent recall
# regression. top_k*2 mirrors the harness's fuse(k=top_k*2).
_POOL_OVERFETCH = 2

# Note candidates are FETCHED from a printed reference, not guessed by
# similarity, so they outrank every searched candidate and survive reranking.
_NOTE_SCORE = 1_000.0

# Cap injected note chunks so a long schedule cannot crowd out the search pool.
_NOTE_MAX = 12


def _note_candidates(
    chunks: Sequence[Mapping[str, object]], pages: Sequence[int], doc_id: str
) -> list[Candidate]:
    """Chunks lying on a resolved note's pages, as Candidates.

    This is the deterministic half of retrieval: the note reference printed on
    the face row (`Property, plant and equipment | 8(a)`) already says where the
    breakdown lives, so those pages are FETCHED rather than searched for.
    Similarity cannot do this -- "Land" is too generic and the schedule sits ~30
    pages from the face -- which is why ~50 taxonomy leaves came back null on
    TCS. Scored above the search pool so reranking cannot drop them."""
    wanted = set(pages)
    if not wanted:
        return []
    out: list[Candidate] = []
    for chunk in chunks:
        if not isinstance(chunk, Mapping):
            continue
        page = chunk.get("page")
        if not isinstance(page, int) or page not in wanted:
            continue
        chunk_id = chunk.get("chunk_id")
        if not isinstance(chunk_id, str):
            continue
        out.append(
            Candidate(
                evidence_id=f"{doc_id}:{chunk_id}",
                text=str(chunk.get("text", "")),
                page=page,
                score=_NOTE_SCORE,
                source_tool="note",
            )
        )
    return out


def _note_pages_for_unit(note_map: NoteMap | None, unit: UnitSpec) -> list[int]:
    """Union of the note pages this unit's fields reference.

    A taxonomy leaf ("Buildings") rarely matches a report label, so each field
    also carries its parent concept's report-side aliases ("property, plant and
    equipment") -- without that bridge only 4 of 402 v4.1 leaves resolved a note
    at all. Every alias contributes: a concept legitimately spans more than one
    note (advances sit in "other assets", interest receivable in "other
    financial assets"), so taking only the first match drops real evidence."""
    if note_map is None:
        return []
    pages: list[int] = []
    seen: set[int] = set()
    for field in unit.fields:
        for label in (field.field_name, *field.note_aliases):
            for page in note_map.pages_for_label(label):
                if page not in seen:
                    seen.add(page)
                    pages.append(page)
    return pages


async def _pool_for(
    *, ctx: ExtractContext, query: str, k: int
) -> list[Candidate]:
    """The Retrieval service's hybrid path -> Candidate list, scoped to this
    Report version. Never raises (decision 10): a failed search degrades to
    an empty pool."""
    pool, _error = await _pool_checked(ctx=ctx, query=query, k=k)
    return pool


# The bases a unit's pool is filtered to IN THE VECTOR STORE (S4): the
# preferred statement set plus `unknown` -- text outside every basis region
# serves either set (`_basis_keep`'s rule, now enforced by retrieval itself).
_POOL_BASES: dict[str, tuple[Basis, ...]] = {
    "consolidated": (Basis.CONSOLIDATED, Basis.UNKNOWN),
    "standalone": (Basis.STANDALONE, Basis.UNKNOWN),
}


async def _pool_checked(
    *, ctx: ExtractContext, query: str, k: int, basis: str = "both"
) -> tuple[list[Candidate], str | None]:
    """`_pool_for`, but saying WHY a pool is empty: (candidates, error).
    An unconfigured or failing retrieval is an error, not "nothing found" --
    storing it as a not-found read would cache a null that no later run
    would ever retry. Never raises.

    S4: pools through the Retrieval service -- the same hybrid path, scope
    enforcement and basis filtering research uses, so extraction and research
    cannot drift apart. With a basis preference the pool arrives
    basis-correct from the store (no over-fetch-then-drop). If the preferred
    basis has NO candidates at all (a consolidated-only report asked for
    standalone), the engine asks again unfiltered: extracting from the only
    basis present beats returning nothing (measured on TCS; see
    `_filter_by_basis`), and the retry is an explicit engine decision, never a
    silent widening inside the service."""
    if ctx.embedder is None or ctx.vector_store is None:
        return [], "retrieval is not configured (no embedder or vector store)"
    if not query.strip():
        return [], None
    service = RetrievalService(
        session=ctx.session, store=ctx.store,
        embedder=ctx.embedder, vector_store=ctx.vector_store,
    )
    bases = _POOL_BASES.get(basis, ())
    evidence, error = await _pool_search(service, ctx=ctx, query=query, k=k, bases=bases)
    if error is None and not evidence and bases:
        log.info("extractor.basis_fallback", doc_id=ctx.doc_id, basis=basis)
        evidence, error = await _pool_search(service, ctx=ctx, query=query, k=k, bases=())
    if error is not None:
        return [], error
    return _candidates(evidence), None


async def _pool_search(
    service: RetrievalService,
    *,
    ctx: ExtractContext,
    query: str,
    k: int,
    bases: tuple[Basis, ...],
) -> tuple[list[Evidence], str | None]:
    request = RetrievalRequest(
        query=query.strip(),
        scope=Scope(doc_ids=(ctx.doc_id,), bases=bases),
        paths=(RetrievalPath.HYBRID,),
        k=max(1, min(k, _MAX_POOL_K)),
    )
    package = await service.retrieve(request)
    outcome = package.path(RetrievalPath.HYBRID.value)
    if outcome is not None and outcome.status == "degraded":
        log.warning("extractor.search_failed", doc_id=ctx.doc_id, error=outcome.reason)
        return [], f"retrieval failed: {outcome.reason}"
    return list(package.evidence), None


# RetrievalRequest's own ceiling on k.
_MAX_POOL_K = 200


def _candidates(evidence: Sequence[Evidence]) -> list[Candidate]:
    return [
        Candidate(
            evidence_id=e.evidence_id,
            text=e.content,
            page=e.page,
            score=e.score if e.score is not None else 0.0,
            source_tool="hybrid",
        )
        for e in evidence
    ]


def _basis_keep(cand_basis: str, preference: str) -> bool:
    """True when a candidate tagged `cand_basis` should be kept for a unit
    whose `basis_preference` is `preference` (TR-1 P4b, design spec sec 6.2).

    `"both"` keeps everything. Otherwise a candidate is kept when its basis
    MATCHES the preference or is `"unknown"` (front-matter/unrecognized
    tables serve either basis) and dropped only when it is the OPPOSITE
    basis. Pure string comparison: never raises."""
    if preference == "both":
        return True
    return cand_basis == preference or cand_basis == "unknown"


def _filter_by_basis(
    candidates: Sequence[Candidate],
    *,
    basis_artifact: Mapping[str, object],
    preference: str,
) -> list[Candidate]:
    """Drop candidates whose basis is the OPPOSITE of `preference`, replacing
    the old `consolidated_start_page` single-cutoff filter with the labeled
    basis-region model (TR-1 P4b). `page_basis` degrades a missing/malformed
    `basis_artifact`, or a candidate with `page=None`, to `"unknown"` --
    which `_basis_keep` always keeps -- so a missing basis artifact serves
    every candidate rather than silently dropping half the document.

    GRACEFUL FALLBACK: if filtering to `preference` would drop EVERY candidate
    -- the preferred basis is entirely absent from the pool, e.g. a
    consolidated-only integrated report against the default
    `standalone` preference -- keep the unfiltered candidates instead of
    starving the unit. Extracting from the only basis present beats returning
    nothing. Never raises."""
    kept = [
        c for c in candidates
        if _basis_keep(page_basis(basis_artifact, c.page), preference)
    ]
    if kept:
        return kept
    # MEASURED: refusing the fallback on a two-basis document (returning [] so a
    # unit could never read the wrong statement set) starves it instead. On TCS
    # it dropped correct fields 19/24 -> 9/24 and filled 125 -> 71, taking every
    # headline total to null -- strictly worse than the mixing it prevented.
    # Retrieval, not this filter, is the place to enforce basis: the pool has to
    # arrive basis-correct. Until it does, extracting from the only candidates a
    # unit has beats returning nothing.
    return list(candidates)


_TABLE_CARD_RE = re.compile(r"^t(\d+)$")


def _card_identity(text: str) -> str:
    """The table card's identity line (statement_type | basis=... | page),
    reusing it verbatim rather than reconstructing one: a card's TEXT always
    opens with `[...]` (see fdi.modules.retrieval.domain.chunks._table_chunks). Strips the
    surrounding brackets when present; a malformed/bracket-less first line is
    returned as-is. Total: never raises on any input shape (an empty `text`
    yields "")."""
    first_line = text.split("\n", 1)[0].strip()
    if len(first_line) >= 2 and first_line.startswith("[") and first_line.endswith("]"):
        return first_line[1:-1]
    return first_line


def _render_table_candidate(
    candidate: Candidate, *, structure: Mapping[str, object]
) -> Candidate:
    """Render a TABLE CARD candidate's `text` as a markdown table fetched
    from `structure["tables"][table_index]["grid"]` (TR-1 P3-wire, design
    spec sec 5.3) -- `table_index` parsed out of its `t{i}` chunk_id
    (evidence_id `f"{doc_id}:t{i}"`). A section-chunk candidate (`s{i}`), an
    out-of-range/missing `table_index`, a missing/malformed grid, or an empty
    render all leave `candidate` UNCHANGED -- the card's own LOCATION-summary
    text still reaches the LLM rather than being lost. `Candidate` is frozen,
    so a rendered candidate is a NEW instance via `dataclasses.replace`.
    Total: never raises (decision 10)."""
    chunk_id = candidate.evidence_id.split(":", 1)[1] if ":" in candidate.evidence_id else ""
    match = _TABLE_CARD_RE.match(chunk_id)
    if match is None:
        return candidate

    table_index = int(match.group(1))
    tables_raw = structure.get("tables") if isinstance(structure, Mapping) else None
    tables = tables_raw if isinstance(tables_raw, list) else []
    if not (0 <= table_index < len(tables)):
        return candidate

    table = tables[table_index]
    if not isinstance(table, Mapping):
        return candidate
    grid = table.get("grid")
    if not isinstance(grid, Mapping):
        return candidate

    rendered = render_table_markdown(repair_headers(grid), identity=_card_identity(candidate.text))
    if not rendered:
        return candidate
    return replace(candidate, text=rendered)


async def extract_unit(
    *,
    ctx: ExtractContext,
    unit: UnitSpec,
    client: ExtractorClient,
    basis_artifact: Mapping[str, object] | None = None,
    structure: Mapping[str, object] | None = None,
    note_map: NoteMap | None = None,
    chunks: Sequence[Mapping[str, object]] | None = None,
    effective_basis: str = "",
) -> list[dict[str, object]]:
    """ONE retrieval for every field in `unit` -- schema v3.1's
    "Retrieve-once, extract-many" -- and as many calls as `read_unit` makes.
    Returns one output_contract record per field, in unit order. Never raises
    (decision 10): a failed search or client call degrades THIS unit's fields
    to well-formed null records and never affects another unit."""
    by_spec: dict[int, dict[str, object]] = {}
    async for read in read_unit(
        ctx=ctx, unit=unit, client=client, basis_artifact=basis_artifact,
        structure=structure, note_map=note_map, chunks=chunks,
        effective_basis=effective_basis,
    ):
        by_spec.update((id(f), r) for f, r in zip(read.fields, read.records, strict=True))
    return [by_spec[id(f)] for f in unit.fields]


@dataclass(frozen=True)
class UnitRead:
    """The Fields of a unit that are settled, and their records: the answers
    of one call, the Fields of a call that failed (`error`), or the ones no
    round answered. `asked` False: nothing was found to read, so the model
    was never called. `call_round` 1 is the first call, 2 a follow-up."""

    fields: tuple[FieldSpec, ...]
    records: list[dict[str, object]]
    asked: bool
    error: str | None
    call_round: int = 0


async def read_unit(
    *,
    ctx: ExtractContext,
    unit: UnitSpec,
    client: ExtractorClient,
    basis_artifact: Mapping[str, object] | None,
    structure: Mapping[str, object] | None,
    note_map: NoteMap | None,
    chunks: Sequence[Mapping[str, object]] | None,
    effective_basis: str,
) -> AsyncIterator[UnitRead]:
    """Read `unit`: retrieve its context once, then ask for its Fields in
    calls no larger than the client's `CallLimits` allow, and again -- over
    the same context -- for the Fields the replies left out (#184). Yields
    after every call, each Field exactly once, so the caller can store what a
    call paid for before the next one starts.

    A follow-up round that answers nothing is the last one. The Fields of a
    call that FAILED are not asked for again: the model-call policy has
    already retried it."""
    ranked, pool_error = await _unit_context(
        ctx=ctx, unit=unit, basis_artifact=basis_artifact, note_map=note_map,
        chunks=chunks, effective_basis=effective_basis,
    )
    if not ranked:
        # Note-follow can still have found pages when search failed; only a
        # unit left with NOTHING to read reports the retrieval error.
        yield UnitRead(unit.fields, assemble_unit_results(unit, {}, ranked), asked=False,
                       error=pool_error)
        return

    prompt_candidates = [
        _render_table_candidate(c, structure=structure or {}) for c in ranked
    ]
    limits = call_limits_of(client)
    pending: list[FieldSpec] = list(unit.fields)
    call_round = 0
    while pending and call_round <= limits.follow_up_rounds:
        call_round += 1
        left_out: list[FieldSpec] = []
        answers = 0
        for fields in split_fields(pending, limits.max_fields_per_call):
            part = replace(unit, fields=fields)
            raw, error = await _ask(ctx=ctx, unit=part, client=client,
                                    candidates=prompt_candidates)
            records = assemble_unit_results(part, raw, ranked)
            if error is not None:
                yield UnitRead(fields, records, asked=True, error=error, call_round=call_round)
                continue
            settled = [(f, r) for f, r in zip(fields, records, strict=True) if r["answered"]]
            left_out += [f for f, r in zip(fields, records, strict=True) if not r["answered"]]
            answers += len(settled)
            log.info("extractor.call", doc_id=ctx.doc_id, unit=unit.unit_id,
                     call_round=call_round, asked=len(fields), answered=len(settled))
            # Even when it settles nothing: the caller commits the call's bill.
            yield UnitRead(tuple(f for f, _ in settled), [r for _, r in settled],
                           asked=True, error=None, call_round=call_round)
        pending = left_out
        if call_round > 1 and not answers:
            break
    if pending:
        log.warning("extractor.unanswered", doc_id=ctx.doc_id, unit=unit.unit_id,
                    call_rounds=call_round, fields=len(pending))
        rest = replace(unit, fields=tuple(pending))
        yield UnitRead(rest.fields, assemble_unit_results(rest, {}, ranked), asked=True,
                       error=f"{NOT_ANSWERED} (asked {call_round} time(s))",
                       call_round=call_round)


NOT_ANSWERED = "the model returned no answer for this Field"


async def _unit_context(
    *,
    ctx: ExtractContext,
    unit: UnitSpec,
    basis_artifact: Mapping[str, object] | None,
    note_map: NoteMap | None,
    chunks: Sequence[Mapping[str, object]] | None,
    effective_basis: str,
) -> tuple[list[Candidate], str | None]:
    """What every call for `unit` reads: (candidates, why the search failed)."""
    top_k = unit_top_k(len(unit.fields))
    pool, pool_error = await _pool_checked(
        ctx=ctx, query=unit.retrieval_query, k=top_k * _POOL_OVERFETCH,
        basis=effective_basis or unit.basis_preference,
    )

    scoped = filter_candidates(
        pool, consolidated_start_page=None, needs_tables=unit_needs_tables(unit),
    )
    # Basis is a DOCUMENT-level decision resolved once by extract_document, not
    # a per-unit one: units that each fall back independently mix statement sets.
    scoped = _filter_by_basis(
        scoped, basis_artifact=basis_artifact or {},
        preference=effective_basis or unit.basis_preference,
    )
    # Note-follow is injected AFTER the filters: these pages were resolved from a
    # printed reference, so no similarity/basis heuristic may discard them.
    note_pages = _note_pages_for_unit(note_map, unit)
    if note_pages:
        have = {c.evidence_id for c in scoped}
        injected = [
            c
            for c in _note_candidates(chunks or [], note_pages, ctx.doc_id)
            if c.evidence_id not in have
        ][:_NOTE_MAX]
        if injected:
            log.info(
                "extractor.note_follow",
                unit=unit.unit_id, pages=len(note_pages), injected=len(injected),
            )
            scoped = injected + list(scoped)
    return rerank_candidates(scoped, unit.locator_keywords, top_k=top_k), pool_error


async def _ask(
    *, ctx: ExtractContext, unit: UnitSpec, client: ExtractorClient,
    candidates: Sequence[Candidate],
) -> tuple[Mapping[str, object], str | None]:
    """One call for every Field in `unit`, billed: (the reply, the error)."""
    _code_system, user = build_unit_messages(unit, candidates)
    prompt, meta = pinned_call(ctx, EXTRACT_UNIT_PROMPT)
    raw: Mapping[str, object] = {}
    usage: LlmCallUsage | None = None
    failure: ModelCallFailed | None = None
    call_error: str | None = None
    ctx.still_ours()
    try:  # never raise (decision 10)
        result = await call_client(client, system=prompt.text, user=user, meta=meta)
        raw = result.data if isinstance(result.data, Mapping) else {}
        usage = result.usage
    except Exception as exc:  # noqa: BLE001 - decision 10
        failure = exc if isinstance(exc, ModelCallFailed) else None
        call_error = f"extraction call failed: {type(exc).__name__}: {exc}"
        log.warning("extractor.call_failed", doc_id=ctx.doc_id, unit=unit.unit_id,
                    error=repr(exc))
    await bill_call(ctx=ctx, meta=meta, usage=usage, failure=failure)
    return raw, call_error


async def extract_field(
    *, ctx: ExtractContext, field: FieldSpec, client: ExtractorClient
) -> dict[str, object]:
    """Single-field extraction, preserved for callers that hold one FieldSpec.
    Pools with the single-field constants (_POOL_K / _EXTRACT_TOP_K) and the
    single-field prompt, exactly as before -- it is NOT routed through
    extract_unit, so its behaviour is unchanged. Never raises."""
    pool = await _pool_for(ctx=ctx, query=field.retrieval_query, k=_POOL_K)
    ranked = rerank_candidates(pool, field.keywords, top_k=_EXTRACT_TOP_K)
    if not ranked:
        return assemble_result(field, {}, ranked)

    _code_system, user = build_extraction_messages(field, ranked)
    prompt, meta = pinned_call(ctx, EXTRACT_FIELD_PROMPT)
    system = prompt.text
    raw: Mapping[str, object] = {}
    usage: LlmCallUsage | None = None
    failure: ModelCallFailed | None = None
    try:  # never raise (decision 10)
        result = await call_client(client, system=system, user=user, meta=meta)
        raw = result.data
        usage = result.usage
    except Exception as exc:  # noqa: BLE001 - decision 10
        failure = exc if isinstance(exc, ModelCallFailed) else None
    await bill_call(ctx=ctx, meta=meta, usage=usage, failure=failure)
    return assemble_result(field, raw, ranked)


async def read_latest_artifact(
    ctx: ExtractContext, stage: str
) -> Mapping[str, object]:
    """The document's latest `stage` artifact body, or `{}` if there is no
    completed run, no artifact key, or the read fails. Never raises
    (decision 10): geometry is an enrichment, and a dead MinIO must degrade
    the highlight, not the document's whole extraction batch."""
    body: Mapping[str, object] = {}
    with contextlib.suppress(Exception):
        run = await RegistryRepository(ctx.session).latest_completed_run(
            ctx.doc_id, stage
        )
        if run is not None and run.artifact_key is not None:
            raw = await ctx.store.get_json(run.artifact_key)
            if isinstance(raw, Mapping):
                body = raw
    return body


def attach_regions(
    record: dict[str, object],
    field: FieldSpec,
    *,
    doc_id: str,
    provenance: Mapping[str, object],
    structure: Mapping[str, object],
) -> dict[str, object]:
    """Add `source.bounding_regions` to one assemble_result record, as
    `{current: [...], prior: [...]}` -- cell-precise when `field`'s keywords
    match a table row (fdi.modules.documents.domain.provenance.resolve_field_regions), falling
    back to the field's whole-table/whole-section geometry
    (resolve_evidence_regions) under `current` with `prior: []` otherwise.
    Never raises."""
    source = record.get("source")
    if not isinstance(source, dict):
        return record
    evidence_ids = source.get("evidence_ids")
    ids: Sequence[object] = evidence_ids if isinstance(evidence_ids, list) else []
    fallback = resolve_evidence_regions(doc_id, ids, provenance, structure)
    source["bounding_regions"] = resolve_field_regions(
        keywords=field.keywords, evidence_ids=ids, structure=structure,
        fallback_current=fallback,
    )
    return record


async def read_chunks_for(ctx: ExtractContext) -> list[Mapping[str, object]]:
    """The document's chunk records, once. Never raises: no chunks -> no
    note-follow, and retrieval degrades to search alone."""
    try:
        return list(await read_chunks(RegistryRepository(ctx.session), ctx.store, ctx.doc_id))
    except Exception:  # noqa: BLE001 - decision 10
        log.info("extractor.chunks_unavailable", doc_id=ctx.doc_id)
        return []


def _face_pages(tables: object, page_lo: int, page_hi: int) -> list[int]:
    """Pages holding a statement face, found by scoring table CONTENT."""
    if not isinstance(tables, list):
        return []
    pages: list[int] = []
    for statement in STATEMENT_ANCHORS:
        for found in find_statement_tables(tables, statement, page_lo, page_hi):
            if found.page not in pages:
                pages.append(found.page)
    return sorted(pages)


async def note_map_for(
    ctx: ExtractContext,
    *,
    basis_artifact: Mapping[str, object],
    preference: str,
) -> NoteMap | None:
    """Build the note index for ONE basis region.

    Scoping to a basis is not optional: a report carrying both consolidated and
    standalone statements has two "note 8", and an unscoped index resolves a
    reference to whichever came first. The AGM notice that follows the
    statements restarts numbering too, so `find_statement_pages` trims the tail.
    Never raises -- a missing OCR artifact degrades to no note-follow."""
    ocr = await read_latest_artifact(ctx, "ocr")
    paragraphs = ocr.get("paragraphs")
    tables = ocr.get("tables")
    if not isinstance(paragraphs, list) or not paragraphs:
        return None
    lo, hi = basis_bounds(basis_artifact, preference)
    pages = find_statement_pages(paragraphs)
    if lo == 0 and hi == 0:
        lo, hi = pages.page_lo, pages.page_hi
    elif pages.page_hi:
        hi = min(hi, pages.page_hi)
    if lo <= 0 or hi < lo:
        return None
    # Which pages carry a FACE is decided by what the tables say, not by what a
    # heading claims. Heading matching returned five pages for TCS -- three of
    # them contents/segment pages that carry no face -- and could not say which
    # statement it had found; scoring a table against the line names Schedule III
    # mandates returns exactly the consolidated and standalone faces, typed.
    # Headings remain the fallback when no table scores (scanned or odd layouts).
    face_pages = _face_pages(tables, lo, hi) or [
        p for p in pages.face_pages if lo <= p <= hi
    ]
    note_map = build_note_map(
        paragraphs,
        tables if isinstance(tables, list) else [],
        face_pages=face_pages,
        page_lo=lo,
        page_hi=hi,
    )
    log.info(
        "extractor.note_map_built",
        doc_id=ctx.doc_id, basis=preference, notes=len(note_map.by_ref),
        labels=len(note_map.by_label), unresolved=len(note_map.unresolved),
    )
    return note_map


async def basis_artifact_for(ctx: ExtractContext) -> Mapping[str, object]:
    """Read this document's `basis` artifact ONCE (TR-1 P4b). Never raises:
    `read_latest_artifact` already degrades a missing run/artifact_key/
    unreadable body to `{}`, and `page_basis` treats an empty/malformed
    artifact as 'every page is unknown' -- which `_basis_keep` always keeps,
    so extraction proceeds unscoped by basis rather than failing. Logged
    here (service layer; the pure `domain` stays log-free) so an absent artifact is
    distinguishable from one with `regions: []` (a document with no
    standalone/consolidated anchors, legitimately unscoped)."""
    basis = await read_latest_artifact(ctx, "basis")
    if not basis:
        log.info("extractor.basis_artifact_missing", doc_id=ctx.doc_id)
        return basis
    regions = basis.get("regions")
    log.info(
        "extractor.basis_artifact_found",
        doc_id=ctx.doc_id,
        region_count=len(regions) if isinstance(regions, list) else 0,
    )
    return basis
