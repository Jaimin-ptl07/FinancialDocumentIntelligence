"""What follows a failed step (E2 spec §5.2): another attempt after a wait, a result it
needs made again, or nothing. In the last case the step is stopped, which holds up only
what comes after it.

The next attempt is a queued row that is due later, so no worker waits with it."""

import random
from collections.abc import Callable, Collection
from typing import Protocol

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.modules.documents.models import ProcessingRun, StageRun
from fdi.modules.documents.pipeline.failures import (
    Failure,
    FailureKind,
    RetryRules,
    Service,
    retry_delay,
)
from fdi.modules.documents.pipeline.resolver import DagResolver, RunHistory
from fdi.modules.documents.pipeline.run import PAID_STAGES
from fdi.modules.documents.repositories.registry import RegistryRepository
from fdi.modules.documents.repositories.steps import StepRepository
from fdi.modules.documents.services.lost_results import make_again
from fdi.modules.documents.services.outages import record_failure
from fdi.modules.documents.services.processing import steps_due

log = structlog.get_logger(__name__)


class RunningStep(Protocol):
    @property
    def id(self) -> str: ...
    @property
    def run_id(self) -> str: ...
    @property
    def doc_id(self) -> str: ...
    @property
    def correlation_id(self) -> str: ...


async def fail_step(
    s: AsyncSession, resolver: DagResolver, step: RunningStep, failure: Failure, *,
    token: str | None, rules: RetryRules, lost: Collection[str] = (),
    served: Collection[Service] | None = None,
    rand: Callable[[], float] = random.random,
) -> bool:
    """Record how the step failed and what follows. Call it under the Report's lock, and
    `settle_run` after it: that would find a step without its next attempt stopped, and
    could close the run. `lost`: the results it needed that are not stored any more.
    `served`: the services that answered it before it failed; None if its worker is gone
    and nobody can tell.

    False, as for `StepRepository.fail`, when this was recorded before: then all that
    belongs to it was too."""
    registry, steps = RegistryRepository(s), StepRepository(s)
    if not await steps.fail(step.id, token, kind=failure.kind, error=failure.detail):
        return False
    row, run = await steps.get_step(step.id), await steps.get_run(step.run_id)
    if row is None or run is None or run.doc_id is None:
        return True  # the Report was deleted
    away = served is not None and await record_failure(
        s, row.id, row.stage_name, failure, rules.breakers, served=served)
    wait: float | None = None
    if row.rerun_requested:
        pass  # `settle_run` queues it afresh, due at once
    elif failure.kind is FailureKind.MISSING_INPUT and lost:
        history = await registry.completed_history(step.doc_id)
        await make_again(steps, resolver, run, row, lost, history=history,
                         due=await steps_due(steps, resolver, run, history))
    elif failure.kind is FailureKind.OUTDATED_INPUT:
        _bring_up_to_date(resolver, run, row.stage_name,
                          await registry.completed_history(step.doc_id))
    elif away:
        wait = 0  # the breaker holds it back, and the attempt is not used up
        await steps.queue_step(
            run_id=step.run_id, doc_id=step.doc_id, stage=row.stage_name,
            attempt=row.attempt, correlation_id=step.correlation_id,
            owed_since=row.owed_since or row.available_at or row.created_at)
    else:
        wait = await _next_wait(steps, row, failure, rules, rand)
        if wait is not None:
            await steps.queue_step(
                run_id=step.run_id, doc_id=step.doc_id, stage=row.stage_name,
                attempt=row.attempt + 1, delay_seconds=wait,
                correlation_id=step.correlation_id)
    await s.flush()
    log.warning("step.attempt_failed", step_id=step.id, doc_id=step.doc_id,
                stage=row.stage_name, attempt=row.attempt, kind=failure.kind.value,
                service=failure.service.value if failure.service else None,
                next_attempt_in=wait, service_away=away)
    return True


async def _next_wait(
    steps: StepRepository, row: StageRun, failure: Failure, rules: RetryRules,
    rand: Callable[[], float],
) -> float | None:
    """Each kind has attempts of its own: a step that waited for a service several times
    may still lose its worker. Together they have a limit too. An attempt that an outage
    ended was made again under its own number, and only the last of each number counts."""
    newest_first = await steps.retry_series(row.processing_run_id or "", row.stage_name)
    series = list({attempt.attempt: attempt for attempt in reversed(newest_first)}.values())
    if len(series) >= rules.total:
        return None
    of_this_kind = sum(attempt.error_kind == failure.kind for attempt in series)
    return retry_delay(failure, of_this_kind, rand=rand, rules=rules)


def _bring_up_to_date(
    resolver: DagResolver, run: ProcessingRun, stage: str, history: RunHistory
) -> None:
    """Have the run make again what `stage` needs, unless it has to already, or that costs
    money. This cannot go round: the step is queued again only when all it needs is
    current, and each of those steps has a limited number of attempts."""
    missing = {name for name in resolver.unsettled(history) - set(run.plan)
               if stage in resolver.plan(name)}
    if missing.isdisjoint(PAID_STAGES):
        run.plan = resolver.ordered(missing.union(run.plan))
