"""`fdi-agent` -- operate the agent runtime (S6, ADR-0008/0009/0010).

    fdi-agent setup-checkpoints
    fdi-agent relay [--once]
    fdi-agent purge-checkpoints [--dry-run]

* `setup-checkpoints` creates LangGraph's checkpoint tables in their own
  `langgraph` schema. A DEPLOY STEP, run beside `alembic upgrade head`
  (docker/compose.yml's `migrate` service runs both); idempotent. Never run
  at task start: its migrations build indexes CONCURRENTLY, which two
  workers starting at once must not race.
* `relay` is the outbox relay -- a long-running service
  (docker/compose.yml `outbox-relay`). Each tick it publishes every unsent
  `outbox_event` row; every few ticks it re-owes work whose worker was lost
  (a run or job `running` under a stale lease) and purges the checkpoints of
  runs finished longer ago than `FDI_AGENT_CHECKPOINT_RETENTION_DAYS`.
  `--once` does one of each and exits (tests, cron, an operator nudge).
  SIGTERM/SIGINT finish the current tick, then exit 0.
* `purge-checkpoints` runs the retention purge once. A run's own record,
  events and tool audit are kept: they are the audit; only its graph state
  goes (so a purged failed run can no longer be resumed).

Nothing here calls a model.
"""

import argparse
import asyncio
import contextlib
import signal
import sys
import time

import structlog

from fdi.pipeline.outbox import OutboxPublisher, publish_pending, sweep_stale
from fdi.platform.checkpoint import delete_threads, run_coroutine, setup_checkpoints
from fdi.platform.config import Settings, get_settings
from fdi.platform.db.agent_repository import AgentRunRepository, OutboxRepository
from fdi.platform.db.engine import make_engine, make_session_factory
from fdi.platform.obs.logging import configure_logging
from fdi.workers.tasks import run_agent_task, run_job_task

log = structlog.get_logger(__name__)

# The sweep and the purge are cheap but not free: run them every N ticks.
SWEEP_EVERY_TICKS = 5
PURGE_EVERY_SECONDS = 3600.0


async def _purge(settings: Settings, *, dry_run: bool = False) -> int:
    engine = make_engine(settings.database_url)
    try:
        factory = make_session_factory(engine)
        purged = 0
        while True:
            async with factory() as s:
                run_ids = await AgentRunRepository(s).purgeable(
                    older_than_days=settings.agent_checkpoint_retention_days)
            if not run_ids:
                return purged
            if dry_run:
                for run_id in run_ids:
                    print(run_id)
                return len(run_ids)
            await delete_threads(settings.database_url, run_ids)
            async with factory() as s:
                await AgentRunRepository(s).mark_purged(run_ids)
                await s.commit()
            purged += len(run_ids)
            log.info("checkpoints.purged", runs=len(run_ids))
    finally:
        await engine.dispose()


async def _relay(settings: Settings, *, once: bool) -> None:
    # Say which broker this process publishes to, rather than inheriting the
    # one fdi.workers.app froze at first import (see fdi.api.app's lifespan).
    run_agent_task.app.conf.broker_url = settings.broker_url
    run_agent_task.app.conf.result_backend = settings.result_backend
    publisher = OutboxPublisher(agent_run=run_agent_task, api_job=run_job_task)
    engine = make_engine(settings.database_url)
    stopping = asyncio.Event()
    if not once:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            # Windows has no add_signal_handler; Ctrl+C still raises there.
            with contextlib.suppress(NotImplementedError, RuntimeError):
                loop.add_signal_handler(sig, stopping.set)
    try:
        factory = make_session_factory(engine)
        tick = 0
        last_purge = 0.0
        log.info("outbox.relay_started", interval_s=settings.outbox_relay_interval_seconds)
        while not stopping.is_set():
            try:
                published = await publish_pending(factory, publisher)
                if published:
                    log.info("outbox.published", count=published)
                if once or tick % SWEEP_EVERY_TICKS == 0:
                    swept = await sweep_stale(factory, lease_seconds=settings.agent_lease_seconds)
                    if swept:
                        # Publish what the sweep re-owed without waiting a tick.
                        await publish_pending(factory, publisher)
                if once or time.monotonic() - last_purge >= PURGE_EVERY_SECONDS:
                    await _purge(settings)
                    last_purge = time.monotonic()
            except Exception as exc:  # noqa: BLE001 -- a relay must outlive a DB blip
                log.error("outbox.relay_tick_failed", error=repr(exc))
            if once:
                return
            tick += 1
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stopping.wait(), settings.outbox_relay_interval_seconds)
        async with factory() as s:
            backlog = await OutboxRepository(s).backlog()
        log.info("outbox.relay_stopped", backlog=backlog)
    finally:
        await engine.dispose()


async def amain(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="fdi-agent", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("setup-checkpoints", help="create the checkpoint schema and tables")
    relay = sub.add_parser("relay", help="run the outbox relay")
    relay.add_argument("--once", action="store_true", help="one tick, then exit")
    purge = sub.add_parser("purge-checkpoints", help="purge checkpoints past retention")
    purge.add_argument("--dry-run", action="store_true", help="list the runs, delete nothing")
    args = parser.parse_args(argv)

    settings = get_settings()
    configure_logging(settings.log_level)
    if args.command == "setup-checkpoints":
        await setup_checkpoints(settings.database_url)
        print("checkpoint tables ready")
        return 0
    if args.command == "relay":
        await _relay(settings, once=args.once)
        return 0
    if args.command == "purge-checkpoints":
        count = await _purge(settings, dry_run=args.dry_run)
        print(f"{'would purge' if args.dry_run else 'purged'} {count} run(s)")
        return 0
    parser.error(f"unknown command {args.command!r}")
    return 2


def main() -> None:
    sys.exit(run_coroutine(amain(sys.argv[1:])))


if __name__ == "__main__":
    main()
