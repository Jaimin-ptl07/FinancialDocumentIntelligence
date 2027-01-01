"""Resolving Reports against the company registry in their own transactions:
what the `company_link` step runs (`resolve_and_commit`)
and the backfill of every already-ingested Report (`backfill_companies`,
`fdi-companies backfill`)."""

from collections.abc import Mapping

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from fdi.infrastructure.storage.artifact_store import ArtifactStore
from fdi.modules.companies.services.registry import CompanyRegistry
from fdi.modules.companies.services.reports import ReportLink
from fdi.modules.companies.stages.company_link import COMPANY_LINK_STAGE
from fdi.modules.companies.stages.issuer import ISSUER_STAGE, IssuerStage
from fdi.modules.documents import (
    REGISTRY,
    DagResolver,
    LeaseCheck,
    RegistryRepository,
    ReportBusy,
    StepDispatcher,
)

ISSUER_QUEUED = "queued: it is filed once the issuer stage has run"
BEING_PROCESSED = "skipped: being processed, run this again later"


async def resolve_and_commit(
    *, session_factory: async_sessionmaker[AsyncSession], store: ArtifactStore, doc_id: str,
    issuer: Mapping[str, object] | None = None, check_lease: LeaseCheck | None = None,
) -> ReportLink:
    """`resolve_report` in its own transaction -- what the `company_link` step runs, and
    what the backfill runs per Report. The step passes the `issuer` result it was given,
    and the check that it is still its worker's to run."""
    async with session_factory() as s:
        if check_lease is not None:
            await RegistryRepository(s).lock_document(doc_id)
            await check_lease(s)
        link = await CompanyRegistry(s, store).resolve_report(doc_id, issuer=issuer)
        await s.commit()
    return link


async def backfill_companies(
    *, session_factory: async_sessionmaker[AsyncSession], store: ArtifactStore,
    dispatcher: StepDispatcher,
) -> list[ReportLink]:
    """File every already-ingested Report by the same path a new upload takes:
    resolve it against the registry if its issuer stage is current, else queue that
    stage and the step that files the Report, alone. Nothing else is
    queued: what follows the issuer stage can call a paid service. A Report whose text
    stages have not completed is skipped -- it will be filed when its own chain
    reaches the issuer stage -- and so is one whose text is out of date, with the
    reason. A Report that is being processed is filed here as well when its issuer stage
    is current, which its run can repeat without harm. Only when that stage would have
    to be queued is it skipped: its run is kept as it is.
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
                                              only={ISSUER_STAGE, COMPANY_LINK_STAGE}):
                    reason = ISSUER_QUEUED
                else:
                    reason = "skipped: the Report was deleted, or is held by a Batch"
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
