"""Resolving Reports against the company registry in their own transactions:
what the worker runs once the issuer stage completes (`resolve_and_commit`)
and the backfill of every already-ingested Report (`backfill_companies`,
`fdi-companies backfill`)."""

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from fdi.infrastructure.storage.artifact_store import ArtifactStore
from fdi.modules.companies.services.registry import CompanyRegistry
from fdi.modules.companies.services.reports import ReportLink
from fdi.modules.companies.stages.issuer import ISSUER_STAGE, IssuerStage
from fdi.modules.documents import (
    REGISTRY,
    DagResolver,
    RegistryRepository,
    ReportBusy,
    StepDispatcher,
)

ISSUER_QUEUED = "queued: the worker files it once the issuer stage has run"
BEING_PROCESSED = "skipped: being processed, run this again later"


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
    *, session_factory: async_sessionmaker[AsyncSession], store: ArtifactStore,
    dispatcher: StepDispatcher,
) -> list[ReportLink]:
    """File every already-ingested Report by the same path a new upload takes:
    resolve it against the registry if its issuer stage is current, else queue that
    stage alone, and the worker files the Report once it has run. Nothing else is
    queued: what follows the issuer stage can call a paid service. A Report whose text
    stages have not completed is skipped -- it will be filed when its own chain
    reaches the issuer stage -- and so is one whose text is out of date, with the
    reason. One that is being processed keeps its run as it is and is skipped too.
    Each Report commits on its own: one that fails is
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
            unsettled = resolver.unsettled(history)
            if (ISSUER_STAGE in unsettled
                    or facts[ISSUER_STAGE].version != IssuerStage.version):
                outdated = [dep for dep in IssuerStage.deps if dep in unsettled]
                if outdated:
                    reason = f"skipped: {', '.join(outdated)} must be made again first"
                elif await dispatcher.request(doc_id=doc_id, from_stage=ISSUER_STAGE,
                                              only={ISSUER_STAGE}):
                    reason = ISSUER_QUEUED
                else:
                    reason = "skipped: the Report was deleted"
                links.append(ReportLink(
                    doc_id=doc_id, company_id=None, cin=None, created_company=False,
                    reason=reason))
                continue
            links.append(
                await resolve_and_commit(
                    session_factory=session_factory, store=store, doc_id=doc_id
                )
            )
        except ReportBusy:
            links.append(ReportLink(
                doc_id=doc_id, company_id=None, cin=None, created_company=False,
                reason=BEING_PROCESSED))
        except Exception as exc:  # noqa: BLE001 -- one Report's failure is its own outcome
            links.append(
                ReportLink(
                    doc_id=doc_id, company_id=None, cin=None, created_company=False,
                    reason=f"backfill failed: {exc!r}",
                )
            )
    await dispatcher.flush()
    return links
