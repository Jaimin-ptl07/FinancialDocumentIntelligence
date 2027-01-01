"""`fdi-companies` -- file already-ingested Reports under their Companies.

    fdi-companies backfill

Reports ingested before the issuer stage existed have no Company. This resolves each
Report whose issuer stage is current against the company registry, and queues that
stage for every other: the worker then files the Report, as it does a new upload, so
there is one way a Report gets its Company (ADR-0003). Idempotent; run it again to
see how the queued ones were filed.

Only the issuer stage is queued, never the ones after it: some call Azure. A Report
whose text is out of date is skipped with the reason; reprocess it. One that is being
processed is filed at once too if its issuer stage is current, and else skipped; run this
again later. For figures filed
under a Company that changed, run `fdi-facts backfill` afterwards.

The console script `fdi-companies` (`fdi.cli.companies`) is a thin root that delegates
here and supplies the one thing a module may not import, the worker's `fdi.run_step`
task. Run it where the FDI_ environment and broker live:

    docker compose exec worker fdi-companies backfill

Prints one line per Report (doc id, CIN, Fiscal year and link status, each
"-" when absent, then the reason) to STDOUT. Exit 0
always: a Report left unfiled is an outcome to read, not a command failure.
"""

import argparse
import asyncio
import sys
from collections.abc import Callable
from typing import Any

from minio import Minio

from fdi.core.config import get_settings
from fdi.infrastructure.db.engine import make_engine, make_session_factory
from fdi.infrastructure.storage.artifact_store import ArtifactStore
from fdi.modules.companies.services.resolution import ISSUER_QUEUED, backfill_companies
from fdi.modules.documents import StepDispatcher


async def amain(argv: list[str], *, step_task: Callable[[], Any]) -> None:
    parser = argparse.ArgumentParser(
        prog="fdi-companies",
        description="File already-ingested Reports under their Companies (ADR-0003).",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("backfill", help="File every ingested Report, or queue its issuer stage.")
    parser.parse_args(argv)

    settings = get_settings()
    store = ArtifactStore(
        Minio(
            settings.s3_endpoint,
            access_key=settings.s3_access_key,
            secret_key=settings.s3_secret_key,
            secure=settings.s3_secure,
        ),
        settings.s3_bucket,
    )
    engine = make_engine(settings.database_url)
    try:
        session_factory = make_session_factory(engine)
        links = await backfill_companies(
            session_factory=session_factory, store=store,
            dispatcher=StepDispatcher.from_settings(session_factory, step_task(), settings),
        )
    finally:
        await engine.dispose()

    for link in links:
        print(
            f"{link.doc_id}\t{link.cin or '-'}\t{link.fiscal_year or '-'}\t"
            f"{link.link_status or '-'}\t{link.reason}"
        )
    filed = sum(1 for link in links if link.company_id is not None)
    queued = sum(1 for link in links if link.reason == ISSUER_QUEUED)
    print(f"filed {filed} of {len(links)} Reports, queued {queued}")


def main(argv: list[str] | None = None, *, step_task: Callable[[], Any]) -> None:
    """Console-script shim; tests drive the loop-free `amain` directly."""
    asyncio.run(amain(argv if argv is not None else sys.argv[1:], step_task=step_task))
