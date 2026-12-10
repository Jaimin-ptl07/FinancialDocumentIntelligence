"""`fdi-graph` -- reload Reports' structure graphs into Postgres (ADR-0026).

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
"""

import argparse
import asyncio
import sys

from minio import Minio

from fdi.infrastructure.db.engine import make_engine, make_session_factory
from fdi.infrastructure.storage.artifact_store import ArtifactStore
from fdi.platform.config import Settings, get_settings
from fdi.platform.db.repository import RegistryRepository
from fdi.platform.obs.logging import new_correlation_id

GRAPH = "graph"
GRAPH_LOAD = "graph_load"


async def _plan(settings: Settings) -> list[tuple[str, str | None]]:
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


async def _backfill(settings: Settings, *, dry_run: bool, force: bool) -> int:
    plan = await _plan(settings)
    for doc_id, _ in plan:
        print(f"{doc_id}\t{GRAPH_LOAD}")
    if dry_run or not plan:
        return len(plan)

    # Imported here: the task module builds the Celery app at import.
    from fdi.workers.tasks import run_stage_task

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


async def amain(argv: list[str]) -> None:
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
    count = await _backfill(get_settings(), dry_run=args.dry_run, force=args.force)
    verb = "would dispatch" if args.dry_run else "dispatched"
    print(f"{verb} graph_load for {count} reports")


def main(argv: list[str] | None = None) -> None:
    """Console-script shim; tests drive the loop-free `amain` directly."""
    asyncio.run(amain(argv if argv is not None else sys.argv[1:]))
