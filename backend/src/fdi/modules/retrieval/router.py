"""`/api/v1/retrieval` and `/api/v1/evidence`: the Retrieval service (S4)
over HTTP.

`POST /retrieval` takes an explicit-scope retrieval request and returns an
Evidence package: the Evidence (one shape for every path, each with a stable
location-based id), the scoped Reports with matched / no_match /
not_processed, the paths that ran with ok / degraded / skipped, and -- for a
cross-document request -- the Evidence grouped by Fiscal year. A store outage
degrades a path in the package; it is not an HTTP error.

`GET /evidence/{evidence_id}` returns one Evidence with its full context (the
whole section, the whole table grid, the page, the note) -- what a
verification step checks a claim against.

Every Invitee may read every Report (public filings); the access-token gate
on `v1_router` is the only check.

Retrieval's unversioned routes live here too, cut out of `fdi.api.routes`
(restructure Task 14) with their bodies verbatim, on two routers the
composition root includes where `fdi.api.routes` registered them:
`search_router` (`/search`, `/retrieve/vector`) right after documents' `router`,
then companies' `POST /entities/resolve`, then `rt_router`
(`/entities/{doc_key}/timeline` .. `/documents/{doc_id}/graph/reading-order`),
then research's `/ask` (Task 17) and extraction's `/extract/document` ..
`/schema/validate`. The route table keeps its order."""

from collections.abc import Mapping
from typing import cast

from fastapi import APIRouter, HTTPException, Query

from fdi.infrastructure.db.engine import SessionDep
from fdi.modules.documents import RegistryRepository, StoreDep
from fdi.modules.documents.domain.ontology import CanonicalConcept
from fdi.modules.facts.domain.evidence import parse_evidence_id
from fdi.modules.retrieval.dependencies import EmbedderDep, GraphStoreDep, VectorStoreDep
from fdi.modules.retrieval.schemas import (
    ConceptCompareRequest,
    ConceptComparisonView,
    ConceptLookupView,
    DocumentStructureView,
    EntityTimelineView,
    EvidencePackageOut,
    GraphNeighborsRequest,
    GraphNeighborsView,
    HybridSearchRequest,
    HybridSearchResultsView,
    HybridSearchResultView,
    InspectedEvidenceOut,
    KeywordHitView,
    KeywordSearchRequest,
    KeywordSearchResultsView,
    ReadingOrderView,
    SearchRequest,
    SearchResultsView,
    SearchResultView,
    TablesView,
    VectorSearchRequest,
    VectorSearchResultsView,
    VectorSearchResultView,
)
from fdi.modules.retrieval.services.entities import (
    compare_concept_across_versions,
    entity_timeline,
)
from fdi.modules.retrieval.services.evidence import RetrievalRequest, inspected_body, package_body
from fdi.modules.retrieval.services.graphquery import (
    document_structure as document_structure_query,
)
from fdi.modules.retrieval.services.graphquery import (
    neighbors as neighbors_query,
)
from fdi.modules.retrieval.services.graphquery import (
    reading_order as reading_order_query,
)
from fdi.modules.retrieval.services.legacy import legacy_search
from fdi.modules.retrieval.services.tables import concept_lookup, get_tables
from fdi.modules.retrieval.services.unified import RetrievalService

router = APIRouter(tags=["retrieval"])
# The unversioned routes (see the module docstring for where each is included).
search_router = APIRouter()
rt_router = APIRouter()


@router.post("/retrieval", response_model=EvidencePackageOut)
async def retrieve(
    body: RetrievalRequest,
    session: SessionDep,
    store: StoreDep,
    embedder: EmbedderDep,
    vector_store: VectorStoreDep,
) -> EvidencePackageOut:
    service = RetrievalService(
        session=session, store=store, embedder=embedder, vector_store=vector_store
    )
    package = await service.retrieve(body)
    return EvidencePackageOut.model_validate(package_body(package))


@router.get("/evidence/{evidence_id}", response_model=InspectedEvidenceOut)
async def inspect_evidence(
    evidence_id: str, session: SessionDep, store: StoreDep
) -> InspectedEvidenceOut:
    if parse_evidence_id(evidence_id) is None:
        raise HTTPException(status_code=422, detail=f"not an Evidence id: {evidence_id!r}")
    inspected = await RetrievalService(session=session, store=store).inspect(evidence_id)
    if inspected is None:
        raise HTTPException(status_code=404, detail=f"Evidence {evidence_id} not found")
    return InspectedEvidenceOut.model_validate(inspected_body(inspected))


# --------------------------------------------------------------------------
# Task 6 (SP-14): POST /search -- the first synchronous, task-free route.
# --------------------------------------------------------------------------


@search_router.post("/search", response_model=SearchResultsView)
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


@search_router.post("/retrieve/vector", response_model=VectorSearchResultsView)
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
# RT-7: cross-document / entity retrieval -- doc_key-scoped filing timeline
# and cross-version concept comparison. `doc_key` IS the entity identity here
# (design spec docs/superpowers/specs/2026-07-18-rt7-crossdoc-entity-
# retrieval-design.md, decision 1) -- distinct from POST /entities/resolve's
# corpus-wide, embedding-similarity `entity_id`, which is recomputed per call
# and therefore not a stable route identifier.
# --------------------------------------------------------------------------


@rt_router.get("/entities/{doc_key}/timeline", response_model=EntityTimelineView)
async def entity_timeline_route(
    doc_key: str, session: SessionDep, store: StoreDep
) -> EntityTimelineView:
    result = await entity_timeline(session=session, store=store, doc_key=doc_key)
    if result is None:
        raise HTTPException(status_code=404, detail=f"no documents for doc_key {doc_key!r}")
    return EntityTimelineView.model_validate(result)


@rt_router.post("/entities/compare", response_model=ConceptComparisonView)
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
# demand via fdi.modules.retrieval.services.tables, the same shape resolve_chunk (RT-1) reads
# `chunks`.
# --------------------------------------------------------------------------


@rt_router.get("/documents/{doc_id}/tables", response_model=TablesView)
async def get_tables_route(
    doc_id: str, session: SessionDep, store: StoreDep, keyword: str | None = Query(default=None)
) -> TablesView:
    tables = await get_tables(session=session, store=store, doc_id=doc_id, keyword=keyword)
    if tables is None:
        raise HTTPException(
            status_code=404, detail=f"no structure artifact for document {doc_id}"
        )
    return TablesView.model_validate({"doc_id": doc_id, "tables": tables})


@rt_router.get("/documents/{doc_id}/concepts/{concept}", response_model=ConceptLookupView)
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


@rt_router.post("/retrieve/keyword", response_model=KeywordSearchResultsView)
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


@rt_router.post("/retrieve", response_model=HybridSearchResultsView)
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


@rt_router.post("/graph/neighbors", response_model=GraphNeighborsView)
async def graph_neighbors(
    body: GraphNeighborsRequest, session: SessionDep, store: StoreDep, graph_store: GraphStoreDep
) -> GraphNeighborsView:
    result = await neighbors_query(
        session=session, store=store, graph_store=graph_store, node_id=body.node_id
    )
    return GraphNeighborsView.model_validate(result)


@rt_router.get("/documents/{doc_id}/graph/structure", response_model=DocumentStructureView)
async def document_structure_route(
    doc_id: str, session: SessionDep, store: StoreDep, graph_store: GraphStoreDep
) -> DocumentStructureView:
    if await RegistryRepository(session).get_document(doc_id) is None:
        raise HTTPException(status_code=404, detail=f"document {doc_id} not found")
    result = await document_structure_query(
        session=session, store=store, graph_store=graph_store, doc_id=doc_id
    )
    return DocumentStructureView.model_validate(result)


@rt_router.get("/documents/{doc_id}/graph/reading-order", response_model=ReadingOrderView)
async def reading_order_route(
    doc_id: str, session: SessionDep, store: StoreDep, graph_store: GraphStoreDep
) -> ReadingOrderView:
    if await RegistryRepository(session).get_document(doc_id) is None:
        raise HTTPException(status_code=404, detail=f"document {doc_id} not found")
    result = await reading_order_query(
        session=session, store=store, graph_store=graph_store, doc_id=doc_id
    )
    return ReadingOrderView.model_validate(result)
