"""`fdi-graph` -- the Neo4j structural graph's schema and repair (#59).

    fdi-graph setup              label backfill + id index/constraint, report
    fdi-graph repair [--dry-run] reload every Report whose nodes share an id

`setup` runs `Neo4jGraphStore.ensure_schema`: it gives every node the shared
`GraphNode` label and makes `GraphNode.id` a unique constraint, which is what
lets graph_load seek each edge's endpoints instead of scanning the whole graph.
The first graph_load after a deploy does the same thing on its own; run this
to do it up front and to see the result. Exit 1 when some Reports' nodes share
an id -- the constraint cannot exist until they are repaired (a plain index
stands in meanwhile, so loads are still indexed).

`repair` fixes those Reports. Before #59 two graph_load runs of one Report
could run at once, and with no constraint their MERGEs each created the node
the other had not committed yet: every node of that Report twice, and every
edge between them up to four times. For each such Report it deletes the
Report's graph, deletes its graph_load receipt and publishes graph_load, which
reloads it from the stored `graph` artifact -- no OCR, no Azure. Until that
run finishes the Report has no graph. Then run `setup` again.

Run it where the FDI_ environment and broker live:

    docker compose -f docker/compose.yml -f docker/compose.override.yml \\
        exec worker fdi-graph setup
"""

import argparse
import asyncio
import sys

from minio import Minio

from fdi.platform.config import Settings, get_settings
from fdi.platform.db.engine import make_engine, make_session_factory
from fdi.platform.db.repository import RegistryRepository
from fdi.platform.graphstore import GraphSchemaStatus, Neo4jGraphStore
from fdi.platform.obs.logging import new_correlation_id
from fdi.platform.storage.artifact_store import ArtifactStore

GRAPH_LOAD = "graph_load"


def _graph_store(settings: Settings) -> Neo4jGraphStore:
    store = Neo4jGraphStore.from_settings(settings)
    if store is None:
        raise SystemExit("Neo4j is not configured (FDI_NEO4J_URI / FDI_NEO4J_PASSWORD)")
    return store


def _report(status: GraphSchemaStatus) -> None:
    print(f"labelled {status.labelled} nodes")
    print("graph_node_id constraint: " + ("present" if status.unique else "ABSENT"))
    for doc_id in status.duplicate_doc_ids:
        print(f"DUPLICATED\t{doc_id}")


async def _repair(settings: Settings, doc_ids: list[str], *, dry_run: bool) -> int:
    engine = make_engine(settings.database_url)
    plan: list[tuple[str, str | None]] = []
    try:
        async with make_session_factory(engine)() as s:
            repo = RegistryRepository(s)
            for doc_id in doc_ids:
                run = await repo.latest_completed_run(doc_id, GRAPH_LOAD)
                plan.append((doc_id, run.artifact_key if run is not None else None))
    finally:
        await engine.dispose()
    for doc_id, _ in plan:
        print(f"{doc_id}\t{GRAPH_LOAD}")
    if dry_run or not plan:
        return len(plan)

    # Imported here: the task module builds the Celery app at import.
    from fdi.workers.tasks import run_stage_task

    client = Minio(
        settings.s3_endpoint, access_key=settings.s3_access_key,
        secret_key=settings.s3_secret_key, secure=settings.s3_secure,
    )
    artifacts = ArtifactStore(client, settings.s3_bucket)
    graph = _graph_store(settings)
    correlation_id = new_correlation_id()
    try:
        for doc_id, receipt in plan:
            graph.delete_document(doc_id)
            if receipt is not None:  # else graph_load's cache would skip the reload
                await artifacts.delete(receipt)
            run_stage_task.apply_async(
                args=[doc_id, GRAPH_LOAD], kwargs={"correlation_id": correlation_id}
            )
    finally:
        graph.close()
    print(f"correlation_id {correlation_id}")
    return len(plan)


async def amain(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(
        prog="fdi-graph", description="Neo4j structural graph: schema setup and repair (#59)."
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("setup", help="Backfill the GraphNode label and create the id constraint.")
    repair = sub.add_parser("repair", help="Reload every Report whose graph nodes share an id.")
    repair.add_argument("--dry-run", action="store_true", help="List them; change nothing.")
    args = parser.parse_args(argv)
    settings = get_settings()

    graph = _graph_store(settings)
    try:
        status = graph.ensure_schema()
    finally:
        graph.close()
    _report(status)

    if args.command == "setup":
        if status.duplicate_doc_ids:
            print("run `fdi-graph repair`, then `fdi-graph setup` again")
            raise SystemExit(1)
        return
    orphans = [d for d in status.duplicate_doc_ids if d is None]
    if orphans:
        print("some duplicated nodes carry no doc_id; delete them by hand", file=sys.stderr)
    doc_ids = [d for d in status.duplicate_doc_ids if d is not None]
    count = await _repair(settings, doc_ids, dry_run=args.dry_run)
    verb = "would reload" if args.dry_run else "dispatched graph_load for"
    print(f"{verb} {count} reports")


def main(argv: list[str] | None = None) -> None:
    """Console-script shim; tests drive the loop-free `amain` directly."""
    asyncio.run(amain(argv if argv is not None else sys.argv[1:]))
