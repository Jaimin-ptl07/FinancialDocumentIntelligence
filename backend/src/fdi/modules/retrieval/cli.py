"""Retrieval's two maintenance commands (R19.1: one module CLI).

`fdi-retrieval` (`main_retrieval`) -- maintain the vector index the Retrieval service reads (S4).

    fdi-retrieval reindex [--dry-run]

Vector schema v3 (ADR-0005) adds filterable `basis` and `kind` scalars, which
Milvus cannot add to a live collection: v3 lives in a NEW collection
(`FDI_MILVUS_COLLECTION`, default `fdi_chunks_v3`), and every Report's rows have
to be written into it. `reindex` queues the `index` stage for every Report
whose `index` inputs (`embedding`, `chunks`, `basis`) are complete. Index stage
v4 is a cache miss for every Report indexed by v3, so the worker performs the
write; `embedding` stays cached, so nothing is re-embedded. As a rule nothing calls
Azure either, but a request also makes an input again that is out of date, with
everything after it: for such a Report that can reach `semantic`, which is paid for.
A Report whose inputs are not complete yet is skipped -- its own chain indexes it when
it gets there.

It can be repeated: each run writes the Report's present chunks again and removes its
entries that are not among them. Run it where the worker's broker lives:

    docker compose exec api fdi-retrieval reindex

Prints one line per Report (doc id, then `queued`/`would queue` or the
missing inputs) to STDOUT. Exit 0 always: a skipped Report is an outcome to
read, not a failure.

`fdi-graph` (`main_graph`) -- reload Reports' structure graphs into Postgres (ADR-0026).

    fdi-graph backfill [--dry-run] [--force]

`backfill` queues `graph_load` for every Report with a completed `graph`
run. The load reads the stored `graph` artifact and calls nothing on Azure, unless
that artifact is out of date: it is then made again first, with what it needs, as for
`reindex`. It REPLACES that Report's rows in `graph_node`/`graph_edge`.

It exists for the move from Neo4j: GraphLoadStage v3 is a cache miss for every
Report loaded by v2, so each queued run really writes. It can be
repeated: each run loads the graph again, also for a Report whose rows were lost
(a restore that skipped the graph tables, say). `--force` deletes the receipt
first, and is not needed for that any more.

Run it where the FDI_ environment and broker live:

    docker compose -f docker/compose.yml -f docker/compose.override.yml \\
        exec worker fdi-graph backfill --dry-run

Prints one line per Report (doc id, then `graph_load`) to STDOUT. Exit 0
always: a Report with no `graph` run is skipped, not an error.

Both commit each request to Postgres, where the workers and the relay find it, and
return before any of it has run: `FDI_STEP_LIMIT_TOTAL` steps run at once. Stages
that read what the queued one writes follow it.

A module sits below the worker entrypoint, so it never imports `fdi.workers.tasks`: the
console-script roots (`fdi.cli.retrieval`, `fdi.cli.retrieval_graph`) pass a
`step_task` loader that imports the `fdi.run_step` task, called only when something is
queued (a dry run never builds the Celery app).
"""

import argparse
import asyncio
import sys
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

from minio import Minio

from fdi.core.config import Settings, get_settings
from fdi.core.logging import new_correlation_id
from fdi.infrastructure.db.engine import make_engine, make_session_factory
from fdi.infrastructure.storage.artifact_store import ArtifactStore
from fdi.modules.documents import RegistryRepository, StepDispatcher
from fdi.modules.retrieval.stages.index import IndexStage

# Returns the `fdi.run_step` Celery task (untyped: Celery ships no stubs).
StepTaskLoader = Callable[[], Any]


@asynccontextmanager
async def _dispatcher(
    settings: Settings, step_task: StepTaskLoader
) -> AsyncIterator[StepDispatcher]:
    """Queues stages; what may run now is sent once, when the command is through."""
    engine = make_engine(settings.database_url)
    try:
        dispatcher = StepDispatcher.from_settings(
            make_session_factory(engine), step_task(), settings)
        yield dispatcher
        await dispatcher.flush()
    finally:
        await engine.dispose()


# ----------------------------------------------------------------- fdi-retrieval


async def _reindex_plan(settings: Settings) -> list[tuple[str, list[str]]]:
    """(doc id, missing index inputs) for every Report, oldest first."""
    engine = make_engine(settings.database_url)
    plan: list[tuple[str, list[str]]] = []
    try:
        async with make_session_factory(engine)() as s:
            repo = RegistryRepository(s)
            for doc in await repo.list_documents():
                missing = [
                    dep for dep in IndexStage.deps
                    if await repo.latest_completed_run(doc.id, dep) is None
                ]
                plan.append((doc.id, missing))
    finally:
        await engine.dispose()
    return plan


async def reindex(
    settings: Settings, *, dry_run: bool, step_task: StepTaskLoader
) -> list[str]:
    plan = await _reindex_plan(settings)
    ready = [doc_id for doc_id, missing in plan if not missing]
    verb = "would queue" if dry_run else "queued"
    for doc_id, missing in plan:
        print(f"{doc_id}\t{verb}" if not missing else f"{doc_id}\tskipped: no {', '.join(missing)}")
    if dry_run or not ready:
        return ready
    correlation_id = new_correlation_id()
    async with _dispatcher(settings, step_task) as dispatcher:
        for doc_id in ready:
            if not await dispatcher.request(doc_id=doc_id, from_stage=IndexStage.name,
                                            correlation_id=correlation_id):
                print(f"{doc_id}\tskipped: deleted meanwhile, or held by a Batch")
    print(f"collection {settings.milvus_collection}\tcorrelation_id {correlation_id}")
    return ready


async def amain_retrieval(argv: list[str], *, step_task: StepTaskLoader) -> None:
    parser = argparse.ArgumentParser(
        prog="fdi-retrieval",
        description="Maintain the vector index the Retrieval service reads (S4).",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    cmd = sub.add_parser(
        "reindex", help="Write every Report's rows into the configured v3 collection."
    )
    cmd.add_argument("--dry-run", action="store_true", help="List the plan; change nothing.")
    args = parser.parse_args(argv)
    if args.command == "reindex":
        await reindex(get_settings(), dry_run=args.dry_run, step_task=step_task)


def main_retrieval(argv: list[str] | None = None, *, step_task: StepTaskLoader) -> None:
    """`fdi-retrieval` (its console-script root is `fdi.cli.retrieval`)."""
    asyncio.run(amain_retrieval(sys.argv[1:] if argv is None else argv, step_task=step_task))


# --------------------------------------------------------------------- fdi-graph

GRAPH = "graph"
GRAPH_LOAD = "graph_load"


async def _graph_plan(settings: Settings) -> list[tuple[str, str | None]]:
    """(doc id, its latest graph_load receipt key or None) for every Report
    with a completed `graph` run, oldest Report first."""
    engine = make_engine(settings.database_url)
    plan: list[tuple[str, str | None]] = []
    try:
        async with make_session_factory(engine)() as s:
            repo = RegistryRepository(s)
            for doc in await repo.list_documents():
                if await repo.latest_completed_run(doc.id, GRAPH) is None:
                    continue
                receipt = await repo.latest_completed_run(doc.id, GRAPH_LOAD)
                plan.append((doc.id, receipt.artifact_key if receipt is not None else None))
    finally:
        await engine.dispose()
    return plan


async def _backfill(
    settings: Settings, *, dry_run: bool, force: bool, step_task: StepTaskLoader
) -> int:
    plan = await _graph_plan(settings)
    for doc_id, _ in plan:
        print(f"{doc_id}\t{GRAPH_LOAD}")
    if dry_run or not plan:
        return len(plan)

    artifacts = ArtifactStore(
        Minio(settings.s3_endpoint, access_key=settings.s3_access_key,
              secret_key=settings.s3_secret_key, secure=settings.s3_secure),
        settings.s3_bucket,
    )
    correlation_id = new_correlation_id()
    async with _dispatcher(settings, step_task) as dispatcher:
        for doc_id, receipt in plan:
            if force and receipt is not None:
                await artifacts.delete(receipt)
            if not await dispatcher.request(doc_id=doc_id, from_stage=GRAPH_LOAD,
                                            correlation_id=correlation_id):
                print(f"{doc_id}\tskipped: deleted meanwhile, or held by a Batch")
    print(f"correlation_id {correlation_id}")
    return len(plan)


async def amain_graph(argv: list[str], *, step_task: StepTaskLoader) -> None:
    parser = argparse.ArgumentParser(
        prog="fdi-graph", description="Reload Reports' structure graphs into Postgres."
    )
    sub = parser.add_subparsers(dest="command", required=True)
    backfill = sub.add_parser(
        "backfill", help="Queue graph_load for every Report with a completed graph run."
    )
    backfill.add_argument("--dry-run", action="store_true", help="List them; change nothing.")
    backfill.add_argument(
        "--force", action="store_true",
        help="Delete each Report's graph_load receipt first. Not needed: it loads again anyway.",
    )
    args = parser.parse_args(argv)
    count = await _backfill(
        get_settings(), dry_run=args.dry_run, force=args.force, step_task=step_task
    )
    verb = "would queue" if args.dry_run else "queued"
    print(f"{verb} graph_load for {count} reports")


def main_graph(argv: list[str] | None = None, *, step_task: StepTaskLoader) -> None:
    """`fdi-graph` (its console-script root is `fdi.cli.retrieval_graph`); tests
    drive the loop-free `amain_graph` directly."""
    asyncio.run(amain_graph(argv if argv is not None else sys.argv[1:], step_task=step_task))
