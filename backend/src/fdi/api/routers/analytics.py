"""`GET /analytics`: corpus totals and per-stage pipeline throughput: an app-level
composition router (R15.1).

It stays at app level, not in a module: the totals and stage throughput are
documents' (its repositories), the costs are priced with usage's prices, and the
chunk count is retrieval's vector store -- no one module owns the screen.
`fdi.api.router` includes this router right after extraction's schema-document router
(which itself took the place after `/ask`), where the route sat, so the route table
keeps its order.
"""

import asyncio
from datetime import datetime

import structlog
from fastapi import APIRouter
from pydantic import BaseModel

from fdi.core.config import get_settings
from fdi.infrastructure.db.engine import SessionDep
from fdi.modules.documents import DocumentRepository, RegistryRepository
from fdi.modules.retrieval import VectorStore, VectorStoreDep
from fdi.modules.usage import UsagePrices
from fdi.shared.llm.pricing import ocr_cost_inr


# The response views.
class CorpusTotalsView(BaseModel):
    """Whole-corpus intake figures. `document_count` counts rows,
    `doc_key_count` counts filings (rows grouped on `coalesce(doc_key, id)`),
    so the two differ by exactly the number of re-uploaded versions."""

    document_count: int
    doc_key_count: int
    total_bytes: int
    latest_ingested_at: datetime | None


class StageThroughputView(BaseModel):
    """One pipeline stage, counted over the LATEST run per (document, stage).
    `median_seconds` covers the `done` runs only, and is null when there are
    none -- a stage that has never succeeded has no throughput, which is not
    the same as a throughput of zero. `cost_inr` (costing feature) is the
    corpus-wide total for this stage's billable calls, priced at read time --
    0.0 for every stage except "ocr" and "semantic", the only two that ever
    make a real Azure call."""

    name: str
    done: int
    running: int
    queued: int
    failed: int
    median_seconds: float | None
    cost_inr: float


class AnalyticsView(BaseModel):
    """`GET /analytics`. Corpus-wide and never paginated: the screen that
    reads it shows totals, and a page of totals is not a total."""

    corpus: CorpusTotalsView
    stages: list[StageThroughputView]
    documents_complete: int
    documents_failed: int
    chunk_count: int
    total_cost_inr: float


log = structlog.get_logger(__name__)

router = APIRouter()


async def _chunk_count(vector_store: VectorStore | None) -> int:
    if vector_store is None:
        return 0
    try:
        return await asyncio.to_thread(vector_store.count)
    except Exception as exc:  # noqa: BLE001 - this screen outlives a Milvus outage
        log.warning("analytics.chunk_count_unavailable", error=repr(exc))
        return 0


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
    chunk_count = await _chunk_count(vector_store)

    settings = get_settings()
    prices = UsagePrices.from_settings(settings)
    corpus_costs = await registry.corpus_cost_totals(prices=prices)
    stage_costs = await registry.stage_cost_totals(prices=prices)
    total_cost_inr = ocr_cost_inr(
        corpus_costs["ocr_page_count"], settings.ocr_cost_per_page_inr
    ) + corpus_costs["llm_cost_usd"] * settings.usd_to_inr_rate

    def _stage_cost_inr(name: str) -> float:
        t = stage_costs.get(name)
        if t is None:
            return 0.0
        return ocr_cost_inr(
            t["ocr_page_count"], settings.ocr_cost_per_page_inr
        ) + t["llm_cost_usd"] * settings.usd_to_inr_rate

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
