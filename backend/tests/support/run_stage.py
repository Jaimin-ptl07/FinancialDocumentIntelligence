"""Running a Report's stages one after another in the test's own process: how the product
did it before steps were kept in Postgres (#216), and still the shortest way for a test to
get a stage's result. The product runs `run_step`; both use the same key, body and usage
(`fdi.modules.documents.pipeline.run`).

When a stage may run (#175). A multi-dep stage is delivered once per dependency
that finishes, so most deliveries come too early. One that finds a dependency not
current (`DagResolver.unsettled`) exits, and nothing polls for it later, so each
such exit relies on another delivery following. One always does:

1. Every run that finishes, cache hits included, dispatches all its successors.
2. A stage D is unsettled only because some dependency U finished after D's last
   run read its inputs or finished. By (1) that finish dispatched D. The delivery
   either runs D; or exits because D's own dependencies are unsettled, and this
   argument applies to them (the DAG is finite); or exits as a duplicate, but only
   while an identical run is D's newest and still going, whose finish does as well.
3. So D finishes again after U and, by (1), dispatches every stage waiting on it.
   A finish unsettles everything below it, so the last thing a stage waits for is
   always the finish of a direct dependency: the one that delivers the stage.

The chain breaks where D's run fails, which its `failed` stage_run shows, or where
a delivery was lost. An explicit request (`requested`) therefore also dispatches
the unsettled stages its plan needs but would not run (`DagResolver.repairs`)."""

import asyncio
from collections.abc import Mapping

import structlog
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from fdi.infrastructure.storage.artifact_store import ArtifactStore
from fdi.modules.documents import DagResolver, RegistryRepository
from fdi.modules.documents.pipeline.effects import EffectAccess, is_effect
from fdi.modules.documents.pipeline.registry import StageRegistry
from fdi.modules.documents.pipeline.run import (
    BodyUsage,
    StageInput,
    body_services,
    execute_body,
    record_usage,
    stage_input,
    stored_output,
)
from fdi.modules.documents.pipeline.stage import Stage

log = structlog.get_logger(__name__)

# How often a delivery looks again at a claim that is about to be released.
CLAIM_POLL_SECONDS = 0.05


async def try_claim_artifact(s: AsyncSession, artifact_key: str) -> bool:
    """Claim the right to build `artifact_key` until this session's transaction ends;
    False if another transaction already holds it. A lock and never a status row (#59), so
    it cannot go stale. The caller keeps the session open, and does not commit it, for as
    long as the work it guards runs."""
    return bool(await s.scalar(select(func.pg_try_advisory_xact_lock(
        func.hashtextextended(f"stage_run:{artifact_key}", 0)))))


async def run_stage(
    *, doc_id: str, stage_name: str, run_id: str, correlation_id: str | None,
    session_factory: async_sessionmaker[AsyncSession], store: ArtifactStore,
    registry: StageRegistry, resolver: DagResolver,
    services: Mapping[str, object] | None = None,
    azure_model: str = "",
    requested: bool = False,
) -> list[str]:
    """Deliver one stage; returns the stages to dispatch next. `requested`: this
    delivery starts a chain (an Invitee's reprocess, a CLI) rather than
    following from a finished dependency."""
    stage = registry.get(stage_name)
    usage = BodyUsage()
    svcs = await body_services(stage_name, services, usage)
    if is_effect(stage):
        svcs |= EffectAccess(session_factory, store).as_services()

    while True:
        async with session_factory() as claim:
            # 1. One short transaction under the document's lock: no run of this
            # document can start or finish between the check, the key and the row.
            async with session_factory() as s:
                repo = RegistryRepository(s)
                await repo.lock_document(doc_id)
                history = await repo.completed_history(doc_id)
                repairs = resolver.repairs(history, stage_name) if requested else []
                unsettled = resolver.unsettled(history)
                waiting = [d for d in stage.deps if d in unsettled]
                if waiting:
                    # No run, no successors: see the module docstring for why
                    # this stage is delivered again.
                    log.info("stage.waiting_on_dependencies", doc_id=doc_id,
                             stage=stage_name, waiting_on=waiting, repairs=repairs)
                    return repairs
                source = await stage_input(s, stage, doc_id, history, svcs, run_id=run_id)

                # 2. claim the run. A fan-in stage is dispatched once per dependency
                # edge, and a cache hit re-dispatches its successors, so two
                # deliveries of the same stage for the same document routinely
                # arrive together (#59: tcs-2024-25 ran `ast` twice, `graph` three
                # times and `graph_load` twice, the two graph_loads side by side for
                # 22 minutes each, writing duplicate graph nodes into the Neo4j
                # store of the time). Only one may work on a given artifact key at a
                # time; a delivery that finds the key claimed exits -- no run row, no
                # successors -- because the holder dispatches them when it finishes.
                # The claim is a transaction-scoped advisory lock held by `claim` for
                # the whole run, so a worker that dies releases it with its
                # connection: nothing to go stale.
                claimed = await try_claim_artifact(claim, source.key)
                if claimed:
                    await repo.start_run(
                        run_id, doc_id, stage_name, stage.version, source.input_hash,
                        correlation_id,
                    )
                    await s.commit()
                else:
                    newest = await repo.latest_run(doc_id, stage_name)
                    if (newest is not None and newest.status == "running"
                            and newest.stage_version == stage.version
                            and newest.input_hash == source.input_hash):
                        log.info(
                            "stage.duplicate_in_flight",
                            doc_id=doc_id, stage=stage_name, artifact_key=source.key,
                        )
                        return repairs
            if claimed:
                return [*repairs, *await _run_claimed(
                    stage, source, doc_id=doc_id, run_id=run_id, correlation_id=correlation_id,
                    session_factory=session_factory, store=store, resolver=resolver,
                    services=svcs, usage=usage, azure_model=azure_model,
                )]
        # The holder has recorded its result and is letting go of the claim (or a
        # later run has overtaken it). Its finish may be older than the one that
        # dispatched this delivery, so exiting could lose the wake-up: look again.
        await asyncio.sleep(CLAIM_POLL_SECONDS)


async def _run_claimed(
    stage: Stage, source: StageInput, *, doc_id: str, run_id: str, correlation_id: str | None,
    session_factory: async_sessionmaker[AsyncSession], store: ArtifactStore,
    resolver: DagResolver, services: Mapping[str, object], usage: BodyUsage, azure_model: str,
) -> list[str]:
    async def save_usage() -> None:
        async with session_factory() as s:
            await record_usage(s, usage, doc_id=doc_id, run_id=run_id,
                               correlation_id=correlation_id, azure_model=azure_model)
            await s.commit()

    # 3. cache hit: record and skip the body. Cache miss: run, validate, store, record.
    output = await stored_output(store, stage, source.key)
    if output is None:
        try:
            output = await execute_body(
                stage, source, doc_id=doc_id, run_id=run_id, correlation_id=correlation_id,
                session_factory=session_factory, store=store, services=services, usage=usage,
            )
        except Exception as exc:
            await save_usage()
            async with session_factory() as s:
                await RegistryRepository(s).fail_run(run_id, repr(exc))
                await s.commit()
            raise
        await save_usage()
    async with session_factory() as s:
        await RegistryRepository(s).finish_run(run_id, output.output_hash, source.key)
        await s.commit()
    return resolver.successors(stage.name)
