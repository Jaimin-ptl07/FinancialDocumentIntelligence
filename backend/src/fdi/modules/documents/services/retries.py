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
from fdi.modules.documents.pipeline.run import PAID_STAGES, SAVED_ANSWER_STAGES
from fdi.modules.documents.repositories.ocr import OcrOperationRepository
from fdi.modules.documents.repositories.paid import PaidAnswerRepository
from fdi.modules.documents.repositories.registry import RegistryRepository
from fdi.modules.documents.repositories.steps import StepRepository
from fdi.modules.documents.services.lost_results import free_from_answers, make_again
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
    owed_since = (row.owed_since or row.available_at or row.created_at) if away else None
    wait: float | None = None
    if row.rerun_requested:
        pass  # `settle_run` queues it afresh, due at once
    elif failure.kind is FailureKind.MISSING_INPUT and lost:
        history = await registry.completed_history(step.doc_id)
        await make_again(steps, resolver, run, row, lost, history=history,
                         due=await steps_due(steps, resolver, run, history),
                         free=await free_from_answers(s, step.doc_id, lost, history))
    elif failure.kind is FailureKind.OUTDATED_INPUT:
        _bring_up_to_date(resolver, run, row.stage_name,
                          await registry.completed_history(step.doc_id))
    elif away and not await steps.owed_longer_than(row.id, rules.breakers.longest_outage):
        wait = 0  # the breaker holds it back, and the attempt is not used up
        await steps.queue_step(
            run_id=step.run_id, doc_id=step.doc_id, stage=row.stage_name,
            attempt=row.attempt, correlation_id=step.correlation_id,
            owed_since=owed_since)
    else:
        # Also while `away`, once the step is owed for as long as an outage may last. The
        # relay does not stop it if other Reports close the breaker again and again.
        got_further = await _got_further(s, row, failure)
        wait = (retry_delay(failure, 1, rand=rand, rules=rules) if got_further
                else await _next_wait(steps, row, failure, rules, rand))
        if row.stage_name == "ocr":
            wait = await _for_ocr(s, step, failure, wait, rules)
        if wait is not None:
            await steps.queue_step(
                run_id=step.run_id, doc_id=step.doc_id, stage=row.stage_name,
                attempt=1 if got_further else row.attempt + 1, delay_seconds=wait,
                correlation_id=step.correlation_id, owed_since=owed_since)
    await s.flush()
    log.warning("step.attempt_failed", step_id=step.id, doc_id=step.doc_id,
                stage=row.stage_name, attempt=row.attempt, kind=failure.kind.value,
                service=failure.service.value if failure.service else None,
                next_attempt_in=wait, service_away=away)
    return True


async def _got_further(s: AsyncSession, row: StageRun, failure: Failure) -> bool:
    """Whether a step that lost its worker had new paid answers saved in this attempt. Its
    attempts then count from one again: many deploys in a row cannot stop a long step. Each
    such round needs a request answered for the first time, so there is an end to them."""
    return (failure.kind is FailureKind.WORKER_LOST
            and row.stage_name in SAVED_ANSWER_STAGES and row.started_at is not None
            and await PaidAnswerRepository(s).gained_since(
                row.doc_id, row.stage_name, row.started_at))


async def _for_ocr(
    s: AsyncSession, step: RunningStep, failure: Failure, wait: float | None, rules: RetryRules
) -> float | None:
    """The wait before the next attempt at `ocr`, or None.

    A PDF that may have been charged for is sent once more per Report, whatever this run
    still allows (`OcrOperations` counts the same way). And if the step stops with one
    unfinished at Azure, its charge is counted now: nobody may ever ask for the result."""
    operations = OcrOperationRepository(s)
    if failure.kind is FailureKind.UNCERTAIN_CHARGE and (
            await operations.lost_count(step.doc_id) >= rules.attempts.get(failure.kind, 1)):
        wait = None
    if wait is not None and failure.kind is FailureKind.UNCERTAIN_CHARGE and (
            failure.service is Service.AZURE_OCR):
        # There is one repeat, and it costs money: not while the same outage goes on.
        wait = max(wait, rules.longest_wait)
    if wait is None:
        await operations.charge_unfinished(step.doc_id, run_id=step.run_id,
                                           correlation_id=step.correlation_id or None)
    return wait


async def last_attempt_for(
    steps: StepRepository, run_id: str, stage: str, rules: RetryRules
) -> frozenset[FailureKind]:
    """The kinds of failure after which the attempt at `stage` that is running would have no
    other: as `_next_wait` decides once it has failed."""
    series = await _counted(steps, run_id, stage)
    if len(series) >= rules.total:
        return frozenset(FailureKind)
    return frozenset(
        kind for kind in FailureKind
        if sum(attempt.error_kind == kind for attempt in series) + 1
        >= rules.attempts.get(kind, 1))


async def _next_wait(
    steps: StepRepository, row: StageRun, failure: Failure, rules: RetryRules,
    rand: Callable[[], float],
) -> float | None:
    """Each kind has attempts of its own: a step that waited for a service several times
    may still lose its worker. Together they have a limit too."""
    series = await _counted(steps, row.processing_run_id or "", row.stage_name)
    if len(series) >= rules.total:
        return None
    of_this_kind = sum(attempt.error_kind == failure.kind for attempt in series)
    return retry_delay(failure, of_this_kind, rand=rand, rules=rules)


async def _counted(steps: StepRepository, run_id: str, stage: str) -> list[StageRun]:
    """The attempts that count. One that an outage ended was made again under its own
    number, and only the last of each number counts."""
    newest_first = await steps.retry_series(run_id, stage)
    return list({attempt.attempt: attempt for attempt in reversed(newest_first)}.values())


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
