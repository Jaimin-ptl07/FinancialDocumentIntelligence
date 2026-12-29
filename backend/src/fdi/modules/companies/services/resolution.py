"""Resolving Reports against the company registry in their own transactions:
what the worker runs once the issuer stage completes (`resolve_and_commit`)
and the backfill of every already-ingested Report (`backfill_companies`,
`fdi-companies backfill`)."""

import uuid

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from fdi.infrastructure.storage.artifact_store import ArtifactStore
from fdi.modules.companies.services.registry import CompanyRegistry
from fdi.modules.companies.services.reports import ReportLink
from fdi.modules.companies.stages.issuer import ISSUER_STAGE, IssuerStage
from fdi.modules.documents import (
    REGISTRY,
    DagResolver,
    RegistryRepository,
    run_stage,
)


async def resolve_and_commit(
    *, session_factory: async_sessionmaker[AsyncSession], store: ArtifactStore, doc_id: str
) -> ReportLink:
    """`resolve_report` in its own transaction -- what the worker runs once the
    issuer stage completes, and what the backfill runs per Report."""
    async with session_factory() as s:
        link = await CompanyRegistry(s, store).resolve_report(doc_id)
        await s.commit()
    return link


async def backfill_companies(
    *, session_factory: async_sessionmaker[AsyncSession], store: ArtifactStore
) -> list[ReportLink]:
    """File every already-ingested Report by the same path a new upload takes:
    run the issuer stage unless its output is current, then resolve the
    Report against the registry. A Report whose text stages have not
    completed is skipped -- it will be filed when its own chain reaches the
    issuer stage. Each Report runs and commits on its own: one that fails is
    reported as unfiled with the error, and the rest are still filed."""
    async with session_factory() as s:
        repo = RegistryRepository(s)
        ready: list[str] = []
        for doc in await repo.list_documents():
            runs = [await repo.latest_completed_run(doc.id, dep) for dep in IssuerStage.deps]
            if all(run is not None for run in runs):
                ready.append(doc.id)
    resolver = DagResolver(REGISTRY.all())
    links: list[ReportLink] = []
    for doc_id in ready:
        try:
            async with session_factory() as s:
                repo = RegistryRepository(s)
                history = await repo.completed_history(doc_id)
                facts = await repo.runs_for_document(doc_id)
            # A run here dispatches no successors, and those would then wait for
            # a redelivery (#175), so not even a cache hit is run needlessly.
            if (ISSUER_STAGE in resolver.unsettled(history)
                    or facts[ISSUER_STAGE].version != IssuerStage.version):
                await run_stage(
                    doc_id=doc_id, stage_name=ISSUER_STAGE, run_id=str(uuid.uuid4()),
                    correlation_id=None, session_factory=session_factory, store=store,
                    registry=REGISTRY, resolver=resolver,
                )
            links.append(
                await resolve_and_commit(
                    session_factory=session_factory, store=store, doc_id=doc_id
                )
            )
        except Exception as exc:  # noqa: BLE001 -- one Report's failure is its own outcome
            links.append(
                ReportLink(
                    doc_id=doc_id, company_id=None, cin=None, created_company=False,
                    reason=f"backfill failed: {exc!r}",
                )
            )
    return links
