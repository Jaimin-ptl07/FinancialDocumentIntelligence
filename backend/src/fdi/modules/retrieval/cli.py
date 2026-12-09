"""Retrieval's two maintenance commands (Task 19, R19.1: one module CLI).

`fdi-retrieval` (`main_retrieval`) -- maintain the vector index the Retrieval service reads (S4).

    fdi-retrieval reindex [--dry-run]

Vector schema v3 (ADR-0005) adds filterable `basis` and `kind` scalars, which
Milvus cannot add to a live collection: v3 lives in a NEW collection
(`FDI_MILVUS_COLLECTION`, default `fdi_chunks_v3`), and every Report's rows have
to be written into it. `reindex` publishes the `index` stage for every Report
whose `index` inputs (`embedding`, `chunks`, `basis`) are complete. Index stage
v4 is a cache miss for every Report indexed by v3, so the worker performs the
write; `embedding` stays cached, so nothing is re-embedded and nothing calls
Azure. A Report whose inputs are not complete yet is skipped -- its own chain
indexes it when it gets there.

Idempotent: once a Report is indexed by v4, re-running publishes a cache hit
that writes nothing. Run it where the worker's broker lives:

    docker compose exec api fdi-retrieval reindex

Prints one line per Report (doc id, then `dispatched`/`would dispatch` or the
missing inputs) to STDOUT. Exit 0 always: a skipped Report is an outcome to
read, not a failure.

`fdi-graph` (`main_graph`) -- reload Reports' structure graphs into Postgres (ADR-0026).

    fdi-graph backfill [--dry-run] [--force]

`backfill` publishes `graph_load` for every Report with a completed `graph`
run. The load reads the stored `graph` artifact -- no OCR, no Azure -- and
REPLACES that Report's rows in `graph_node`/`graph_edge`.

It exists for the move from Neo4j: GraphLoadStage v3 is a cache miss for every
Report loaded by v2, so each dispatched run really writes. Once a Report has a
v3 receipt, a plain re-run is a cache hit that writes nothing; `--force`
deletes that receipt first, for a Report whose rows were lost (a restore that
skipped the graph tables, say).

Run it where the FDI_ environment and broker live:

    docker compose -f docker/compose.yml -f docker/compose.override.yml \\
        exec worker fdi-graph backfill --dry-run

Prints one line per Report (doc id, then `graph_load`) to STDOUT. Exit 0
always: a Report with no `graph` run is skipped, not an error.

Both publish the `fdi.run_stage` Celery task. A module sits below the worker
entrypoint, so it never imports `fdi.workers.tasks`: the console-script roots
(`fdi.cli.retrieval`, `fdi.cli.retrieval_graph`) pass a `stage_task` loader that
imports it, called only when something is dispatched (a dry run never builds the
Celery app), exactly where each command imported it before.
"""

import argparse
import asyncio
import sys
from collections.abc import Callable
from typing import Any

from minio import Minio

from fdi.core.config import Settings, get_settings
from fdi.core.logging import new_correlation_id
from fdi.infrastructure.db.engine import make_engine, make_session_factory
from fdi.infrastructure.storage.artifact_store import ArtifactStore
from fdi.modules.documents import RegistryRepository
from fdi.modules.retrieval.stages.index import IndexStage

# Returns the `fdi.run_stage` Celery task (untyped: Celery ships no stubs).
StageTaskLoader = Callable[[], Any]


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
    settings: Settings, *, dry_run: bool, stage_task: StageTaskLoader
) -> list[str]:
    plan = await _reindex_plan(settings)
    ready = [doc_id for doc_id, missing in plan if not missing]
    verb = "would dispatch" if dry_run else "dispatched"
    for doc_id, missing in plan:
        print(f"{doc_id}\t{verb}" if not missing else f"{doc_id}\tskipped: no {', '.join(missing)}")
    if dry_run or not ready:
        return ready
    # Loaded here: the task module builds the Celery app at import.
    run_stage_task = stage_task()

    correlation_id = new_correlation_id()
    for doc_id in ready:
        run_stage_task.apply_async(
            args=[doc_id, IndexStage.name], kwargs={"correlation_id": correlation_id}
        )
    print(f"collection {settings.milvus_collection}\tcorrelation_id {correlation_id}")
    return ready


async def amain_retrieval(argv: list[str], *, stage_task: StageTaskLoader) -> None:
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
        await reindex(get_settings(), dry_run=args.dry_run, stage_task=stage_task)


def main_retrieval(argv: list[str] | None = None, *, stage_task: StageTaskLoader) -> None:
    """`fdi-retrieval` (its console-script root is `fdi.cli.retrieval`)."""
    asyncio.run(amain_retrieval(sys.argv[1:] if argv is None else argv, stage_task=stage_task))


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
    settings: Settings, *, dry_run: bool, force: bool, stage_task: StageTaskLoader
) -> int:
    plan = await _graph_plan(settings)
    for doc_id, _ in plan:
        print(f"{doc_id}\t{GRAPH_LOAD}")
    if dry_run or not plan:
        return len(plan)

    # Loaded here: the task module builds the Celery app at import.
    run_stage_task = stage_task()

    artifacts = ArtifactStore(
        Minio(settings.s3_endpoint, access_key=settings.s3_access_key,
              secret_key=settings.s3_secret_key, secure=settings.s3_secure),
        settings.s3_bucket,
    )
    correlation_id = new_correlation_id()
    for doc_id, receipt in plan:
        if force and receipt is not None:  # else a v3 receipt is a cache hit
            await artifacts.delete(receipt)
        run_stage_task.apply_async(
            args=[doc_id, GRAPH_LOAD], kwargs={"correlation_id": correlation_id}
        )
    print(f"correlation_id {correlation_id}")
    return len(plan)


async def amain_graph(argv: list[str], *, stage_task: StageTaskLoader) -> None:
    parser = argparse.ArgumentParser(
        prog="fdi-graph", description="Reload Reports' structure graphs into Postgres."
    )
    sub = parser.add_subparsers(dest="command", required=True)
    backfill = sub.add_parser(
        "backfill", help="Publish graph_load for every Report with a completed graph run."
    )
    backfill.add_argument("--dry-run", action="store_true", help="List them; change nothing.")
    backfill.add_argument(
        "--force", action="store_true",
        help="Delete each Report's graph_load receipt first, so the load re-runs.",
    )
    args = parser.parse_args(argv)
    count = await _backfill(
        get_settings(), dry_run=args.dry_run, force=args.force, stage_task=stage_task
    )
    verb = "would dispatch" if args.dry_run else "dispatched"
    print(f"{verb} graph_load for {count} reports")


def main_graph(argv: list[str] | None = None, *, stage_task: StageTaskLoader) -> None:
    """`fdi-graph` (its console-script root is `fdi.cli.retrieval_graph`); tests
    drive the loop-free `amain_graph` directly."""
    asyncio.run(amain_graph(argv if argv is not None else sys.argv[1:], stage_task=stage_task))
