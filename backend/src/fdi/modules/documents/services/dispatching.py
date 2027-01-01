"""Sending queued steps to workers, and finding the ones that were lost (E2 spec §4.4).

Postgres is the queue. A message only says "look at this step": it may be lost, late or
delivered twice, and the step is run once all the same. So nothing here has to reach
every step by itself. Whoever finished or requested something dispatches at once, and the
relay does the same every few seconds, from what the database holds.

Every transaction takes these locks in this order: the Report's, a step's row, the
claims (only `run_step`), a service's (`repositories/health.py`), the Batch's
(`repositories/batches.py`). The dispatcher takes its own, then rows, then services';
it never waits for a row, and nobody waits for the dispatcher while holding another lock."""

import asyncio
from collections import defaultdict
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from functools import partial
from typing import Final, Protocol, Self

import structlog
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from fdi.core.config import Settings
from fdi.infrastructure.db.bounded import BoundedTransactions
from fdi.modules.documents.domain.health import Away, HealthView
from fdi.modules.documents.domain.lanes import EVERY_LANE, Lanes
from fdi.modules.documents.pipeline.breakers import is_held_back, services_to_try
from fdi.modules.documents.pipeline.failures import (
    DEFAULT_RULES,
    BreakerRules,
    Failure,
    FailureKind,
    RetryRules,
    classify,
)
from fdi.modules.documents.pipeline.planning import must_wait, waits_for, with_effects
from fdi.modules.documents.pipeline.registry import REGISTRY
from fdi.modules.documents.pipeline.resolver import DagResolver
from fdi.modules.documents.repositories.dispatch import DispatchRepository, OpenStep
from fdi.modules.documents.repositories.registry import RegistryRepository
from fdi.modules.documents.repositories.steps import StepRepository
from fdi.modules.documents.services.outages import (
    record_failure,
    services_away,
    start_tests,
)
from fdi.modules.documents.services.processing import (
    HeldByBatch,
    ReportGone,
    request_processing,
    settle_run,
)
from fdi.modules.documents.services.retries import fail_step

log = structlog.get_logger(__name__)

# Longer than waiting for the dispatcher at work and giving up on a broker take together.
FLUSH_SECONDS: Final = 30


class StepSender(Protocol):
    """The slice of the `fdi.run_step` Celery task this needs. Celery is untyped, so
    mypy does not check the real one; tests/unit/test_celery_app.py does."""

    def apply_async(self, args: list[object], kwargs: dict[str, object], *, queue: str,
                    time_limit: int) -> object: ...


@dataclass(frozen=True)
class DispatchLimits:
    """`lanes`: how many steps may be running or on their way to a worker. A message no
    worker took within `resend_after_seconds` is taken for lost. The time limits are in
    seconds, by stage."""

    lanes: Lanes = field(default_factory=Lanes)
    resend_after_seconds: int = 300
    time_limits: Mapping[str, int] = field(
        default_factory=lambda: {"ocr": 1800, "semantic": 14400})
    default_time_limit: int = 3600
    breakers: BreakerRules = field(default_factory=BreakerRules)

    @classmethod
    def from_settings(cls, settings: Settings) -> Self:
        return cls(
            lanes=Lanes(total=settings.step_limit_total, split=settings.split_lanes,
                        azure=settings.step_limit_azure, steps=settings.step_limit_steps),
            resend_after_seconds=settings.step_resend_after_seconds,
            time_limits={"ocr": settings.step_time_limit_ocr_seconds,
                         "semantic": settings.step_time_limit_semantic_seconds},
            default_time_limit=settings.step_time_limit_default_seconds,
            breakers=RetryRules.from_settings(settings).breakers,
        )

    def time_limit(self, stage: str) -> int:
        return self.time_limits.get(stage, self.default_time_limit)


def choose_steps(
    open_steps: Sequence[OpenStep], resolver: DagResolver, lanes: Lanes,
    away: Away | None = None,
) -> list[OpenStep]:
    """The steps to send now, given every open step in the order to send them. One that
    needs a service that is `away` is sent only to try it, one step for each service.
    In each lane Batches together get no more than their share of its places."""
    away = dict(away or {})
    stages = set(resolver.topological_order())
    open_in_run: defaultdict[str, list[str]] = defaultdict(list)
    for step in open_steps:
        if step.stage in stages:
            open_in_run[step.run_id].append(step.stage)

    def waiting(step: OpenStep) -> bool:
        """It can only run after another open step of its run, so it takes no place."""
        return must_wait(resolver, step.stage, open_in_run[step.run_id])

    def takes_place(step: OpenStep) -> bool:
        # The worker that gets the message of one that waits, for a step or for a
        # service, gives it back.
        return step.running or step.sent and not waiting(step) and not is_held_back(
            step.stage, step.id, away)

    taken = [step for step in open_steps if takes_place(step)]
    free = {lane: lane.limit - sum(lane.takes(step.stage) for step in taken)
            for lane in lanes.all()}
    for_batches = {lane: lane.for_batches - sum(
        step.in_batch for step in taken if lane.takes(step.stage)) for lane in free}
    chosen: list[OpenStep] = []
    for step in open_steps:
        lane = lanes.of(step.stage)
        if free[lane] <= 0 or step.in_batch and for_batches[lane] <= 0:
            continue
        if not step.due or step.stage not in stages or waiting(step):
            continue
        tests = services_to_try(step.stage, away)
        if tests is None:
            continue
        away |= dict.fromkeys(tests, HealthView(test_step_id=step.id))
        chosen.append(step)
        free[lane] -= 1
        for_batches[lane] -= step.in_batch
    return chosen


async def dispatch_due(
    session_factory: async_sessionmaker[AsyncSession], sender: StepSender,
    limits: DispatchLimits, *, resolver: DagResolver | None = None,
) -> int:
    """Send the steps that are due and that `limits` allows. Returns how many.

    A step is stamped as sent in the transaction that sent it. If that is lost the step
    gets a second message, and whoever is late finds it claimed. A broker that refuses
    one message is not tried again in this call; what it took stays sent."""
    async with session_factory() as s:
        sent = await _send_due(s, sender=sender, limits=limits,
                               resolver=resolver or DagResolver(REGISTRY.all()))
        await s.commit()
    return sent


async def _send_due(
    s: AsyncSession, *, sender: StepSender, limits: DispatchLimits, resolver: DagResolver,
    wait: bool = True,
) -> int:
    """`dispatch_due` in the caller's transaction. Without `wait` it does nothing while
    another dispatcher is at work."""
    queue = DispatchRepository(s)
    if wait:
        await queue.lock_dispatch(EVERY_LANE)
    elif not await queue.try_lock_dispatch(EVERY_LANE):
        return 0
    away = await services_away(s, limits.breakers)
    chosen = choose_steps(
        await queue.open_steps(limits.resend_after_seconds), resolver, limits.lanes, away)
    if not chosen:
        return 0
    unsent = await queue.lock_unsent([c.id for c in chosen], limits.resend_after_seconds)
    sent: list[OpenStep] = []
    for step in chosen:
        if step.id not in unsent:
            continue
        try:
            # In another thread: connecting to a broker that is down takes seconds.
            await asyncio.to_thread(partial(
                sender.apply_async, args=[step.id],
                kwargs={"correlation_id": step.correlation_id},
                queue=limits.lanes.of(step.stage).queue,
                time_limit=limits.time_limit(step.stage)))
        except Exception as exc:  # noqa: BLE001 -- the relay sends it
            log.warning("step.publish_failed", step_id=step.id, stage=step.stage,
                        error=repr(exc))
            break
        sent.append(step)
    if sent:
        await queue.mark_sent([step.id for step in sent])
    # Only now: the workers wait for these rows while they end a step.
    await start_tests(s, [(service, step.id) for step in sent
                          for service in services_to_try(step.stage, away) or ()],
                      limits.breakers)
    return len(sent)


class StepDispatcher:
    """How a route, a command or a worker sends what it has just committed."""

    def __init__(
        self, session_factory: async_sessionmaker[AsyncSession], sender: StepSender,
        limits: DispatchLimits, resolver: DagResolver, *, database_url: str,
    ) -> None:
        self._session_factory, self._sender = session_factory, sender
        self._limits, self._resolver = limits, resolver
        self._database_url = database_url

    @classmethod
    def from_settings(
        cls, session_factory: async_sessionmaker[AsyncSession], sender: StepSender,
        settings: Settings, *, database_url: str | None = None,
    ) -> Self:
        """For every registered stage, so call it once `fdi.workers.tasks` is imported."""
        return cls(session_factory, sender, DispatchLimits.from_settings(settings),
                   DagResolver(REGISTRY.all()),
                   database_url=database_url or settings.database_url)

    async def request(
        self, *, doc_id: str, from_stage: str, correlation_id: str = "",
        only: Collection[str] | None = None,
    ) -> bool:
        """Queue a stage in a transaction of its own, for a command that goes through
        many Reports: it calls `flush` once, at the end. False if the Report was deleted
        since the command listed it, or is held by a Batch: the log says which."""
        try:
            async with self._session_factory() as s:
                await request_processing(
                    s, self._resolver, doc_id=doc_id, from_stage=from_stage,
                    correlation_id=correlation_id, only=only)
                await s.commit()
        except ReportGone:
            log.warning("step.report_gone", doc_id=doc_id, stage=from_stage)
            return False
        except HeldByBatch as exc:
            log.warning("step.report_held", doc_id=doc_id, stage=from_stage, reason=str(exc))
            return False
        return True

    async def flush(self, *, wait: bool = False) -> None:
        """Send what is due. Never raises, and ends in time even when Postgres stops
        answering: the steps are committed, and the relay sends what this does not.

        Nothing is sent while another dispatcher is at work, which can be for seconds
        when RabbitMQ is away. A worker passes `wait`: the other one may have read the
        queue just before this worker's step ended, and its successor would then wait
        for the relay."""
        transactions = BoundedTransactions(self._database_url)
        try:
            await transactions.run(
                partial(_send_due, sender=self._sender, limits=self._limits,
                        resolver=self._resolver, wait=wait), seconds=FLUSH_SECONDS)
        except Exception as exc:  # noqa: BLE001 -- see above
            log.warning("step.dispatch_failed", error=repr(exc))
        finally:
            await transactions.close()


async def postpone_step(
    s: AsyncSession, step_id: str, error: str, *, cause: BaseException | None = None,
    breakers: BreakerRules = DEFAULT_RULES.breakers,
) -> bool:
    """Record that a delivery failed before it could claim its step, and have the step
    sent again later. That is not the step's fault: it stays queued and uses no attempt.
    False if the step is not queued: another delivery has it.

    `cause` counts against the service it came from. Once that is away the step has no
    wait of its own, and stops with the others when the outage lasts too long."""
    steps = StepRepository(s)
    step = await steps.get_step(step_id)
    if step is None:
        return False
    doc_id, stage = step.doc_id, step.stage_name
    await RegistryRepository(s).lock_document(doc_id)
    if not await steps.lock_queued(step_id):
        return False
    if cause is not None and await record_failure(
            s, step_id, stage, classify(cause, stage), breakers):
        await steps.wait_for_service(step_id, error)
    elif not await steps.postpone(step_id, error):
        return False
    log.warning("step.not_started", step_id=step_id, doc_id=doc_id, stage=stage, error=error)
    return True


async def sweep_lost_steps(
    s: AsyncSession, lease_seconds: int, *, limits: DispatchLimits | None = None,
    rules: RetryRules = DEFAULT_RULES, resolver: DagResolver | None = None,
) -> int:
    """End every step whose worker is gone and queue its next attempt, if `rules` allow
    one. Nothing while another sweep is at work. A `StaleSweeper`: it never commits, and
    shares its transaction with others."""
    if not await DispatchRepository(s).try_lock_sweep():
        return 0
    limits, resolver = limits or DispatchLimits(), resolver or DagResolver(REGISTRY.all())
    find = partial(DispatchRepository(s).lost_steps, lease_seconds=lease_seconds,
                   time_limits=limits.time_limits, default_time_limit=limits.default_time_limit)
    swept = 0
    for found in await find():
        try:
            async with s.begin_nested():  # one Report's trouble is not the others'
                # Never waited for: this transaction keeps every Report it has locked,
                # and a worker may hold one of them while it waits for another.
                if not await RegistryRepository(s).try_lock_document(found.doc_id):
                    continue
                for step in await find(step_id=found.id):
                    kind = (FailureKind.TIMED_OUT if step.timed_out
                            else FailureKind.WORKER_LOST)
                    await fail_step(
                        s, resolver, step, token=None, rules=rules,
                        failure=Failure(kind, None, None, _lost_error(
                            step.timed_out, limits.time_limit(step.stage), lease_seconds)))
                    await settle_run(s, resolver, step.run_id)
                    swept += 1
        except Exception as exc:  # noqa: BLE001 -- the next sweep finds it again
            log.error("step.sweep_failed", step_id=found.id, doc_id=found.doc_id,
                      error=repr(exc))
    return swept


def _lost_error(timed_out: bool, time_limit: int, lease_seconds: int) -> str:
    if timed_out:
        return f"stopped after its time limit of {time_limit} s"
    return f"its worker sent no sign of life for {lease_seconds} s"


async def repair_runs(
    session_factory: async_sessionmaker[AsyncSession], resolver: DagResolver
) -> int:
    """Settle every open Processing run that has no open step: queue what it still owes,
    or close it. Returns how many it settled. Reports without an open run are not looked
    at, however old their results are."""
    async with session_factory() as s:
        idle = await DispatchRepository(s).idle_runs()
    repaired = 0
    for run_id in idle:
        try:
            async with session_factory() as s:
                queued = await settle_run(s, resolver, run_id)
                await s.commit()
        except Exception as exc:  # noqa: BLE001 -- the next check finds it again
            log.error("processing.repair_failed", run_id=run_id, error=repr(exc))
            continue
        log.warning("processing.run_repaired", run_id=run_id, queued=len(queued))
        repaired += 1
    return repaired


def restart_points(resolver: DagResolver, stages: Collection[str]) -> list[str]:
    """Those of `stages` that none of the others comes before: run again, they bring all
    the rest with them."""
    return sorted(s for s in stages if not waits_for(resolver, s, stages))


def steps_alone(resolver: DagResolver, plan: Collection[str]) -> set[str]:
    """The steps of a Processing run's `plan` that were asked for without what follows
    them (`request_processing` with `only`): none of their results goes on to a step that
    the plan holds to its end.

    A plan keeps only names, so this is told from its shape. One stored before a new step
    was added lacks that step, and is still whole if it holds another that follows. An
    effect does not count: every plan that lacks one gets it (`with_effects`)."""
    alone: set[str] = set()
    for step in reversed([s for s in resolver.topological_order() if s in plan]):
        following = {n for n in resolver.successors(step) if not resolver.is_effect(n)}
        if following and following & set(plan) <= alone:
            alone.add(step)
    return alone


@dataclass(frozen=True)
class ClosedSteps:
    """`restart`: the stages to reprocess each unfinished Report from; from any earlier
    one, results it has would be made, and perhaps paid for, again. `backfill`: the
    Reports with an unfinished step that reprocessing is wrong for. That is one asked for
    alone, as reprocessing starts what follows a stage too, and an effect, which the
    release before does not know as a step. `held`: as `restart`, for the Reports that a
    Batch held back. Nobody has started them, and to reprocess them may cost much."""

    restart: Mapping[str, Sequence[str]]
    backfill: Sequence[str]
    held: Mapping[str, Sequence[str]] = field(default_factory=dict)


async def close_open_steps(
    s: AsyncSession, resolver: DagResolver | None = None
) -> ClosedSteps:
    """End everything that is queued or running, for a rollback to a release that does
    not know queued steps, or not all of these."""
    resolver = resolver or DagResolver(REGISTRY.all())
    queue = DispatchRepository(s)
    owed = await queue.open_stages()
    restart = {doc_id: restart_points(resolver, stages) for doc_id, stages in owed.items()}
    backfill: list[str] = []
    held: set[str] = set()
    for run in await queue.open_runs():
        if run.held:
            held.add(run.doc_id)
        stages = owed.get(run.doc_id, set())
        alone = steps_alone(resolver, run.plan)
        history = await RegistryRepository(s).completed_history(run.doc_id)
        unfinished = with_effects(resolver, run.plan) & resolver.unsettled(history)
        # Without an open step a row was lost, and the repair check has not run yet.
        # Beside a step that is left out, what waits for it must still be listed.
        if not stages or alone:
            stages = stages.union(unfinished, run.requested_steps)
        # Also one that failed, or is not due yet: nothing of it is open.
        effects = {stage for stage in stages | unfinished if resolver.is_effect(stage)}
        restart[run.doc_id] = restart_points(resolver, stages - alone - effects)
        # Reprocessing files and projects the Report when it passes what an effect needs.
        if stages & alone or any(
                not waits_for(resolver, effect, restart[run.doc_id]) for effect in effects):
            backfill.append(run.doc_id)
    await queue.close_everything("ended by fdi-agent close-open-steps")
    unfinished_reports = {
        doc_id: stages for doc_id, stages in sorted(restart.items()) if stages}
    return ClosedSteps(
        restart={d: stages for d, stages in unfinished_reports.items() if d not in held},
        backfill=sorted(backfill),
        held={d: stages for d, stages in unfinished_reports.items() if d in held})
