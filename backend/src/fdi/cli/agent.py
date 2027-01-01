"""`fdi-agent` -- operate the agent runtime (S6, ADR-0008/0009/0010).

    fdi-agent setup-checkpoints
    fdi-agent seed-registry [--code-revision REV]
    fdi-agent registry-export --out FILE [--since ISO-TIME]
    fdi-agent registry-import FILE [--as-email EMAIL]
    fdi-agent relay [--once]
    fdi-agent purge-checkpoints [--dry-run]
    fdi-agent purge-activity [--dry-run]
    fdi-agent health
    fdi-agent costs [--days N]
    fdi-agent fail-run RUN_ID [--reason TEXT]
    fdi-agent close-open-steps
    fdi-agent setup-langfuse
    fdi-agent purge-langfuse [--days N] [--dry-run]

* `setup-checkpoints` creates LangGraph's checkpoint tables in their own
  `langgraph` schema. A DEPLOY STEP, run beside `alembic upgrade head`
  (docker/compose.yml's `migrate` service runs both); idempotent. Never run
  at task start: its migrations build indexes CONCURRENTLY, which two
  workers starting at once must not race.
* `seed-registry` (registry R1, #117) seeds the prompt and model registry from
  code: every in-code prompt becomes `live` at its own version, every
  Operation gets a v1 model config from settings, and a prompt whose code text
  differs from every registry version becomes a `code` draft (live is never
  changed). A DEPLOY STEP after `setup-checkpoints`; idempotent.
* `registry-export` / `registry-import` (registry R5, spec sec 5.8) promote
  approved versions from `local` to `prod`: export writes the versions
  approved here (approved at or after `--since`) with their approval
  evidence as a JSON bundle; import, run on prod, makes them live there at
  the same name, number and hash (origin `import`, an `llm_registry.promoted`
  Audit event each). Import is all or nothing and idempotent: a version
  already present is skipped, and one present with a different hash refuses
  the whole bundle (exit 1). It runs as `system`; `--as-email` names the
  admin doing it.
* `relay` is the outbox relay -- a long-running service
  (docker/compose.yml `outbox-relay`). Each tick it publishes every unsent
  `outbox_event` row; every few ticks it re-owes work whose worker was lost
  (a run or job `running` under a stale lease) and purges the checkpoints of
  runs finished longer ago than `FDI_AGENT_CHECKPOINT_RETENTION_DAYS`, and
  drops daily-quota windows older than a week and the answers kept for 24
  hours for requests that are sent again.
  It also keeps Reports moving (E2): each tick it sends the steps that are due,
  every few ticks it ends the steps whose worker was lost and queues them again,
  and stops those that waited a day for a service that is away
  (`FDI_CIRCUIT_BREAKER_LONGEST_OUTAGE_SECONDS`), and every
  `FDI_REPAIR_CHECK_INTERVAL_SECONDS` it looks for Processing runs
  with nothing queued or running (`FDI_REPAIR_CHECK_ENABLED`). Each of these
  duties fails on its own: RabbitMQ being down does not stop the sweeps. If one
  never ends, because its connection went silent, the relay exits after
  `FDI_RELAY_STUCK_AFTER_SECONDS` and is started again (`fdi.cli.watchdog`).
  With Atlas configured it also finishes corrections of Extracted values:
  approved ones take effect, lost outcomes are looked up (ADR-0029).
  `--once` does one of each and exits (tests, cron, an operator nudge).
  SIGTERM/SIGINT finish the current tick, then exit 0.
* `purge-checkpoints` runs the retention purge once. A run's own record,
  events and tool audit are kept: they are the audit; only its graph state
  goes (so a purged failed run can no longer be resumed).
* `purge-activity` (S10) summarises and deletes the events and tool audit of
  runs ended more than `FDI_AGENT_ACTIVITY_RETENTION_DAYS` ago (checkpoints
  already purged); the summary stays on the run. The relay runs it hourly.
* `health` (S10) checks the alert conditions once -- stuck runs, outbox
  backlog, error rate, today's spend -- prints them, sends them to Sentry, and
  exits 1 if any holds (cron, a deploy check). The relay checks every minute.
* `costs` (S10) prints model spend per day, per Invitee and per completed
  Agent task over the last N days (design §16.2).
* `fail-run` (S10, runbook) marks a stuck run failed with a reason, so its
  Invitee sees it ended and can resume it from its checkpoint.
* `close-open-steps` (E2) ends every queued or running step and every open
  Processing run, and prints a line `<report id> <stage>` for each stage an
  unfinished Report has to be reprocessed from. Reports with an unfinished backfill,
  or still to be filed or projected, are named on stderr, with what to run for them. For a
  rollback to an older release: stop the workers, the relay and the API first.
* `setup-langfuse` (O3, ADR-0024) checks the self-hosted Langfuse is
  reachable with the project keys, makes it price every model as the usage
  ledger does -- one model definition per distinct model of the live model
  configs, at that config's prices (registry R3), or the settings model at
  `FDI_LLM_*_COST_PER_MTOK_USD` when the registry cannot be read -- creates
  the run-quality score configs, and prints the trace-link template.
  Idempotent.
* `purge-langfuse` (O3) deletes Langfuse traces older than
  `FDI_LANGFUSE_RETENTION_DAYS` (180): the self-hosted edition has no
  retention setting. Run it daily (cron) beside the stack.

Nothing here calls a model.
"""

import argparse
import asyncio
import contextlib
import json
import signal
import sys
import time
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any

import structlog
from atlas import Atlas
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from fdi.cli.watchdog import Watchdog, answers, count_statements
from fdi.core.config import Settings, get_settings
from fdi.core.logging import configure_logging
from fdi.infrastructure.db.engine import make_engine, make_session_factory
from fdi.modules.agents.infrastructure.checkpointer import (
    delete_threads,
    run_coroutine,
    setup_checkpoints,
)
from fdi.modules.agents.repositories.runs import AgentRunRepository
from fdi.modules.agents.runtime.ops import (
    INFO,
    Alert,
    AlertSink,
    AlertThresholds,
    check_alerts,
    spend_report,
    summarise_activity,
)
from fdi.modules.documents import (
    REGISTRY,
    DagResolver,
    DispatchLimits,
    close_open_steps,
    dispatch_due,
    repair_runs,
    stop_waiting_steps,
)
from fdi.modules.extraction.services.corrections import (
    atlas_from_settings,
    settle_corrections,
)
from fdi.modules.identity.repository import UserRepository
from fdi.modules.jobs import (
    OutboxPublisher,
    OutboxRepository,
    forget_old_answers,
    publish_pending,
    sweep_stale,
)
from fdi.modules.llmops import (
    GateRefused,
    LlmRegistryRepository,
    NotAdmin,
    PromotionRefused,
    export_approved,
    import_approved,
    live_model_prices,
    resolve_code_revision,
    seed_registry,
)
from fdi.modules.usage import DailyQuota, SpendCap
from fdi.workers.composition import ALL_PROMPTS
from fdi.workers.tasks import run_agent_task, run_job_task, run_step_task

log = structlog.get_logger(__name__)

# The sweep and the purge are cheap but not free: run them every N ticks.
SWEEP_EVERY_TICKS = 5
PURGE_EVERY_SECONDS = 3600.0
ALERT_EVERY_SECONDS = 60.0
# How soon an approved correction takes effect.
CORRECTIONS_EVERY_SECONDS = 5.0


async def _purge(
    settings: Settings, *, dry_run: bool = False, progress: Callable[[], None] | None = None,
) -> int:
    """`progress` is called after each run: its checkpoints go through psycopg, which
    `count_statements` does not see."""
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
            await delete_threads(settings.database_url, run_ids, on_deleted=progress)
            async with factory() as s:
                await AgentRunRepository(s).mark_purged(run_ids)
                await s.commit()
            purged += len(run_ids)
            log.info("checkpoints.purged", runs=len(run_ids))
    finally:
        await engine.dispose()


async def _alerts(settings: Settings, factory: object, sink: AlertSink) -> list[Alert]:
    async with factory() as s:  # type: ignore[operator]
        alerts = await check_alerts(s, AlertThresholds.from_settings(settings),
                                    SpendCap.from_settings(settings))
    sink.emit(alerts)
    return alerts


def health_report(alerts: Sequence[Alert]) -> tuple[list[str], int]:
    """`fdi-agent health`'s lines and exit code: every alert is printed (an
    INFO one marked `info`), but only a real alert makes it exit 1."""
    lines = [f"{'info ' if a.severity == INFO else ''}{a.kind}: {a.message}" for a in alerts]
    problems = sum(1 for a in alerts if a.severity != INFO)
    lines.append("healthy" if not problems else f"{problems} alert(s)")
    return lines, 1 if problems else 0


async def _settle_corrections_forever(
    factory: "async_sessionmaker[AsyncSession]", atlas: Atlas
) -> None:
    while True:
        try:
            await settle_corrections(factory, atlas)
        except Exception as exc:  # noqa: BLE001 -- must outlive a DB blip
            log.error("corrections.settle_failed", error=repr(exc))
        await asyncio.sleep(CORRECTIONS_EVERY_SECONDS)


async def _duty(name: str, work: Awaitable[object]) -> bool:
    """One of the relay's duties. Its failure is logged, and the others still run: a
    broker that is down must not stop what only needs the database."""
    try:
        await work
    except Exception as exc:  # noqa: BLE001 -- a relay must outlive a DB blip
        log.error("outbox.relay_tick_failed", duty=name, error=repr(exc))
        return False
    return True


async def _publish(
    factory: "async_sessionmaker[AsyncSession]", publisher: OutboxPublisher
) -> None:
    published = await publish_pending(factory, publisher)
    if published:
        log.info("outbox.published", count=published)


async def _housekeeping(
    settings: Settings, factory: "async_sessionmaker[AsyncSession]",
    progress: Callable[[], None],
) -> None:
    await _purge(settings, progress=progress)
    await summarise_activity(
        factory, retention_days=settings.agent_activity_retention_days)
    await DailyQuota(factory, window_seconds=settings.rate_limit_window_seconds).purge()
    await forget_old_answers(factory)


async def _relay(settings: Settings, *, once: bool) -> None:
    # Say which broker this process publishes to, rather than inheriting the
    # one fdi.workers.app froze at its first conf read (see fdi.lifespan).
    run_agent_task.app.conf.broker_url = settings.broker_url
    run_agent_task.app.conf.result_backend = settings.result_backend
    publisher = OutboxPublisher(agent_run=run_agent_task, api_job=run_job_task)
    engine = make_engine(settings.database_url)
    atlas = atlas_from_settings(settings)
    corrections: asyncio.Task[None] | None = None
    stopping = asyncio.Event()
    if not once:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            # Windows has no add_signal_handler; Ctrl+C still raises there.
            with contextlib.suppress(NotImplementedError, RuntimeError):
                loop.add_signal_handler(sig, stopping.set)
    try:
        factory = make_session_factory(engine)
        if atlas is not None:
            # Its own task: a slow Atlas must not hold up the queue.
            corrections = asyncio.create_task(
                settle_corrections(factory, atlas) if once
                else _settle_corrections_forever(factory, atlas))
        tick = 0
        last_purge = 0.0
        last_alert = time.monotonic()  # after a downtime the workers have to start first
        next_repair = 0.0
        limits = DispatchLimits.from_settings(settings)
        resolver = DagResolver(REGISTRY.all())
        sink = AlertSink(cooldown_seconds=settings.alert_cooldown_seconds)
        log.info("outbox.relay_started", interval_s=settings.outbox_relay_interval_seconds)
        watchdog = Watchdog(stuck_after=settings.relay_stuck_after_seconds,
                            database_answers=partial(answers, settings.database_url))
        with watchdog, count_statements(watchdog.progress):
            while not stopping.is_set():
                if once or tick % SWEEP_EVERY_TICKS == 0:
                    await _duty("sweep", sweep_stale(
                        factory, lease_seconds=settings.agent_lease_seconds))
                    await _duty("outages", stop_waiting_steps(
                        factory, resolver, limits.breakers))
                if settings.repair_check_enabled and (once or time.monotonic() >= next_repair):
                    await _duty("repair", repair_runs(factory, resolver))
                    next_repair = time.monotonic() + settings.repair_check_interval_seconds
                # After the sweeps, so that what they queued again is sent in this tick.
                await _duty("publish", _publish(factory, publisher))
                await _duty("dispatch", dispatch_due(
                    factory, run_step_task, limits, resolver=resolver))
                # Tried again next tick if it fails.
                if ((once or time.monotonic() - last_purge >= PURGE_EVERY_SECONDS)
                        and await _duty("purge", _housekeeping(
                            settings, factory, watchdog.progress))):
                    last_purge = time.monotonic()
                if ((once or time.monotonic() - last_alert >= ALERT_EVERY_SECONDS)
                        and await _duty("alerts", _alerts(settings, factory, sink))):
                    last_alert = time.monotonic()
                if once:
                    if corrections is not None:
                        await corrections
                    return
                watchdog.progress()
                tick += 1
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stopping.wait(), settings.outbox_relay_interval_seconds)
        async with factory() as s:
            backlog = await OutboxRepository(s).backlog()
        log.info("outbox.relay_stopped", backlog=backlog)
    finally:
        if corrections is not None:
            # Cut off anywhere, a correction is finished by the next relay.
            corrections.cancel()
            await asyncio.gather(corrections, return_exceptions=True)
        if atlas is not None:
            await atlas.aclose()
        await engine.dispose()


async def _seed_registry(settings: Settings, code_revision: str | None) -> int:
    engine = make_engine(settings.database_url)
    try:
        async with make_session_factory(engine)() as s:
            report = await seed_registry(s, settings, ALL_PROMPTS, code_revision=code_revision)
            await s.commit()
    finally:
        await engine.dispose()
    print(f"seeded {len(report.seeded_prompts)} prompt(s), {len(report.seeded_models)} "
          f"model config(s); {len(report.code_drafts)} code draft(s)")
    for name in report.code_drafts:
        print(f"  code draft: {name}")
    return 0


def _aware(value: str) -> datetime:
    """An ISO time; one without an offset is UTC."""
    moment = datetime.fromisoformat(value)
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def _write_json(path: str, value: object) -> None:
    Path(path).write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n",
                          encoding="utf-8")


def _read_json(path: str) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


async def _registry_export(settings: Settings, out: str, since: datetime | None) -> int:
    engine = make_engine(settings.database_url)
    try:
        async with make_session_factory(engine)() as s:
            bundle = await export_approved(s, since, settings=settings)
    finally:
        await engine.dispose()
    await asyncio.to_thread(_write_json, out, bundle)
    print(f"exported {len(bundle['versions'])} approved version(s) to {out}")
    for entry in bundle["versions"]:
        print(f"  {entry['kind']} {entry['name_or_op']} v{entry['version']}")
    return 0


async def _registry_import(settings: Settings, path: str, as_email: str | None) -> int:
    try:
        bundle = await asyncio.to_thread(_read_json, path)
    except (OSError, ValueError) as exc:
        print(f"cannot read the bundle {path}: {exc}")
        return 1
    engine = make_engine(settings.database_url)
    try:
        async with make_session_factory(engine)() as s:
            user_id: str | None = None
            if as_email is not None:
                user = await UserRepository(s).get_by_email(as_email)
                if user is None:
                    print(f"no account {as_email}")
                    return 1
                user_id = user.id
            try:
                report = await import_approved(s, bundle, user_id=user_id)
            except (PromotionRefused, GateRefused, NotAdmin) as exc:
                await s.rollback()
                print(f"import refused: {exc}")
                return 1
            await s.commit()
    finally:
        await engine.dispose()
    for label in report.imported:
        print(f"imported {label}")
    for label in report.skipped:
        print(f"skipped {label} (already here)")
    for note in report.notes:
        print(f"note: {note}")
    print(f"{len(report.imported)} imported, {len(report.skipped)} skipped")
    return 0


async def amain(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="fdi-agent", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("setup-checkpoints", help="create the checkpoint schema and tables")
    seed = sub.add_parser("seed-registry", help="seed the prompt/model registry from code")
    seed.add_argument("--code-revision", default=None,
                      help="the code revision recorded on seeded rows and code drafts")
    export = sub.add_parser("registry-export",
                            help="write the versions approved here as a promotion bundle")
    export.add_argument("--out", required=True, help="the bundle file to write (JSON)")
    export.add_argument("--since", type=_aware, default=None,
                        help="only versions approved at or after this ISO time (UTC if no offset)")
    imp = sub.add_parser("registry-import",
                         help="make a promotion bundle's versions live here")
    imp.add_argument("file", help="the bundle file (JSON) from registry-export")
    imp.add_argument("--as-email", default=None,
                     help="the admin doing the import (recorded on the Audit events)")
    relay = sub.add_parser("relay", help="run the outbox relay")
    relay.add_argument("--once", action="store_true", help="one tick, then exit")
    purge = sub.add_parser("purge-checkpoints", help="purge checkpoints past retention")
    purge.add_argument("--dry-run", action="store_true", help="list the runs, delete nothing")
    activity = sub.add_parser("purge-activity",
                              help="summarise and delete run events/tool audit past retention")
    activity.add_argument("--dry-run", action="store_true", help="list the runs, change nothing")
    sub.add_parser("health", help="check the alert conditions once; exit 1 if any holds")
    costs = sub.add_parser("costs", help="model spend per day, Invitee and completed task")
    costs.add_argument("--days", type=int, default=7)
    fail = sub.add_parser("fail-run", help="mark a stuck run failed (it stays resumable)")
    fail.add_argument("run_id")
    fail.add_argument("--reason", default="marked failed by an operator")
    sub.add_parser("close-open-steps",
                   help="end every open step and Processing run (before a rollback)")
    sub.add_parser("setup-langfuse",
                   help="check Langfuse, set the live models' prices, create score configs")
    lf_purge = sub.add_parser("purge-langfuse", help="delete Langfuse traces past retention")
    lf_purge.add_argument("--days", type=int, default=None,
                          help="override FDI_LANGFUSE_RETENTION_DAYS")
    lf_purge.add_argument("--dry-run", action="store_true", help="count, delete nothing")
    args = parser.parse_args(argv)

    settings = get_settings()
    configure_logging(settings.log_level)
    if args.command == "setup-checkpoints":
        await setup_checkpoints(settings.database_url)
        print("checkpoint tables ready")
        return 0
    if args.command == "seed-registry":
        return await _seed_registry(settings, resolve_code_revision(args.code_revision, settings))
    if args.command == "registry-export":
        return await _registry_export(settings, args.out, args.since)
    if args.command == "registry-import":
        return await _registry_import(settings, args.file, args.as_email)
    if args.command == "relay":
        await _relay(settings, once=args.once)
        return 0
    if args.command == "purge-checkpoints":
        count = await _purge(settings, dry_run=args.dry_run)
        print(f"{'would purge' if args.dry_run else 'purged'} {count} run(s)")
        return 0
    if args.command in ("purge-activity", "health", "costs", "fail-run", "close-open-steps"):
        return await _operate(settings, args)
    if args.command == "setup-langfuse":
        return _langfuse(settings, args, await _langfuse_model_prices(settings))
    if args.command == "purge-langfuse":
        return _langfuse(settings, args)
    parser.error(f"unknown command {args.command!r}")
    return 2


async def _operate(settings: Settings, args: argparse.Namespace) -> int:
    engine = make_engine(settings.database_url)
    try:
        factory = make_session_factory(engine)
        if args.command == "purge-activity":
            runs = await summarise_activity(
                factory, retention_days=settings.agent_activity_retention_days,
                dry_run=args.dry_run)
            for run_id in runs if args.dry_run else ():
                print(run_id)
            print(f"{'would summarise' if args.dry_run else 'summarised'} {len(runs)} run(s)")
            return 0
        if args.command == "health":
            lines, code = health_report(await _alerts(settings, factory,
                                                      AlertSink(cooldown_seconds=0)))
            for line in lines:
                print(line)
            return code
        if args.command == "costs":
            async with factory() as s:
                report = await spend_report(s, SpendCap.from_settings(settings), days=args.days)
            print("day         calls   input_tok  output_tok      INR")
            for r in report.by_day:
                print(f"{r.day}  {r.calls:6d}  {r.input_tokens:10d}  {r.output_tokens:10d}  "
                      f"{r.inr:8.2f}")
            print("\nday         invitee                               calls      INR")
            for r in report.by_invitee:
                print(f"{r.day}  {r.user_id or '(pipeline)':36s}  {r.calls:5d}  {r.inr:8.2f}")
            per_task = report.inr_per_completed_task
            print(f"\nagent spend INR {report.agent_inr:.2f} over {report.completed_tasks} "
                  f"completed task(s): INR "
                  f"{'n/a' if per_task is None else f'{per_task:.2f}'} per completed task")
            return 0
        if args.command == "fail-run":
            from fdi.modules.agents.runtime.runs import fail_stuck_run

            async with factory() as s:
                ok = await fail_stuck_run(s, args.run_id, reason=args.reason)
                await s.commit()
            print("marked failed" if ok else "not running (nothing changed)")
            return 0 if ok else 1
        if args.command == "close-open-steps":
            async with factory() as s:
                closed = await close_open_steps(s)
                await s.commit()
            for doc_id, stages in closed.restart.items():
                for stage in stages:
                    print(f"{doc_id}\t{stage}")
            # Apart from the list, which the rollback saves to a file.
            print(f"{len(closed.restart)} unfinished report(s) to reprocess", file=sys.stderr)
            if closed.backfill:
                print("Do not reprocess these from issuer, which would pay for the stages after "
                      "it. On the older release run `fdi-companies backfill` and then "
                      "`fdi-facts backfill`, for: " + ", ".join(closed.backfill),
                      file=sys.stderr)
            if closed.held:
                print("These waited in a Batch that had not started or was paused. To reprocess "
                      "them may cost much, so that is for whoever owns the Batch to decide:",
                      file=sys.stderr)
                for doc_id, stages in closed.held.items():
                    print(f"{doc_id}\t{', '.join(stages)}", file=sys.stderr)
            return 0
    finally:
        await engine.dispose()
    return 2


async def _langfuse_model_prices(settings: Settings) -> dict[str, tuple[float, float]]:
    """{model: (input, output) USD per 1M tokens} to give Langfuse: every
    model the live registry may call (registry R3), or -- when the registry
    cannot be read -- the settings model at the settings prices, as before."""
    fallback = {settings.gpt_model: (settings.llm_input_cost_per_mtok_usd,
                                     settings.llm_output_cost_per_mtok_usd)}
    engine = None
    try:
        engine = make_engine(settings.database_url)
        async with make_session_factory(engine)() as s:
            live = await LlmRegistryRepository(s).live_models()
    except Exception as exc:  # noqa: BLE001 -- any registry failure: price as before
        log.warning("setup_langfuse.registry_unreadable", error=repr(exc))
        print(f"registry unreadable ({type(exc).__name__}); pricing the settings model only")
        return fallback
    finally:
        if engine is not None:
            await engine.dispose()
    return live_model_prices(live, settings)


def _langfuse(settings: Settings, args: argparse.Namespace,
              model_prices: dict[str, tuple[float, float]] | None = None) -> int:
    """The Langfuse operator commands. Exit 1 when Langfuse is not
    configured or cannot be reached; nothing else depends on it."""
    from datetime import UTC, datetime, timedelta

    import httpx

    from fdi.modules.agents.infrastructure.langfuse_api import LangfuseApi
    from fdi.observability.langfuse import LangfuseConfig

    config = LangfuseConfig.from_settings(settings)
    if config is None:
        print("Langfuse is not configured: set FDI_LANGFUSE_HOST, FDI_LANGFUSE_PUBLIC_KEY "
              "and FDI_LANGFUSE_SECRET_KEY")
        return 1
    api = LangfuseApi(config)
    try:
        version = api.health()
        api.check_keys()
        if args.command == "purge-langfuse":
            days = args.days or settings.langfuse_retention_days
            before = datetime.now(UTC) - timedelta(days=days)
            count = api.purge_traces(before, dry_run=args.dry_run)
            print(f"{'would delete' if args.dry_run else 'deleted'} {count} trace(s) "
                  f"older than {days} day(s)")
            return 0
        print(f"langfuse {version} at {config.host}: reachable, keys accepted")
        if model_prices is None:
            model_prices = {settings.gpt_model: (settings.llm_input_cost_per_mtok_usd,
                                                 settings.llm_output_cost_per_mtok_usd)}
        for model, state in api.ensure_models(model_prices).items():
            i, o = model_prices[model]
            print(f"model price for {model} (${i} / ${o} per M): {state}")
        made = api.ensure_score_configs()
        print(f"score configs created: {', '.join(made) if made else 'none (all present)'}")
        print(f"trace links: {settings.langfuse_ui_url.rstrip('/')}/trace/<trace_id> "
              "(trace_id = llm_usage_event.trace_id)")
        return 0
    except httpx.HTTPError as exc:
        print(f"langfuse at {config.host} failed: {exc!r}")
        return 1
    finally:
        api.close()


def main() -> None:
    sys.exit(run_coroutine(amain(sys.argv[1:])))


if __name__ == "__main__":
    main()
