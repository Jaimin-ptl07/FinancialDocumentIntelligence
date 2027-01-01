"""What an outage of an outside service does to the steps that need it (E2 spec §5.3).

While a service is away its steps stay queued and use no attempt. The dispatcher sends one
of them at a time to try it, and the first that the service serves lets the others go.

Nothing but the database connects the workers, so each of them finds out from the rows
of `service_health` (`repositories/health.py`, which also states the order of locks)."""

from collections.abc import Collection, Iterable

import structlog
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from fdi.modules.documents.domain.health import STEP_SERVICE, Away, needed_services
from fdi.modules.documents.pipeline.breakers import is_held_back, says_away
from fdi.modules.documents.pipeline.failures import (
    BreakerRules,
    Failure,
    FailureKind,
    Service,
)
from fdi.modules.documents.pipeline.resolver import DagResolver
from fdi.modules.documents.pipeline.run import BodyUsage, StageOutput
from fdi.modules.documents.repositories.health import HealthRepository
from fdi.modules.documents.repositories.ocr import OcrOperationRepository
from fdi.modules.documents.repositories.registry import RegistryRepository
from fdi.modules.documents.repositories.steps import StepRepository
from fdi.modules.documents.services.ocr_operations import OcrOperations
from fdi.modules.documents.services.paid_calls import PaidCalls
from fdi.modules.documents.services.processing import settle_run

log = structlog.get_logger(__name__)


async def services_away(s: AsyncSession, rules: BreakerRules) -> Away:
    return await HealthRepository(s, rules).blocked() if rules.enabled else {}


async def must_wait_for_service(
    s: AsyncSession, step_id: str, stage: str, rules: BreakerRules
) -> bool:
    """Asked at the claim: a message may have been on its way since before the outage."""
    return is_held_back(stage, step_id, await services_away(s, rules))


async def start_tests(
    s: AsyncSession, tests: Iterable[tuple[Service, str]], rules: BreakerRules
) -> None:
    """Have steps that were just sent try these services. If one came back meanwhile the
    step runs as any other; if another step tries it, the claim gives this one back."""
    for service, step_id in sorted(tests):
        await HealthRepository(s, rules).take_test(service, step_id)


async def record_failure(
    s: AsyncSession, step_id: str, stage: str, failure: Failure, rules: BreakerRules, *,
    served: Collection[Service] = (),
) -> bool:
    """What a failure says about the services the step needs, under the locks of the Report
    and the step. True if it is an outage's and not the step's: also for the failure that
    opened the breaker, and for a step that was at work at that moment.

    Not so if that service is among those that `served` the step before it failed. It
    counts as away all the same, but such a step was paid for, and could go on so for ever
    if that used no attempt. Nor for an uncertain charge, of which a Report has few."""
    if not rules.enabled:
        return False
    health, away = HealthRepository(s, rules), False
    for service in needed_services(stage):
        if service == failure.service and says_away(failure, stage):
            away = await health.failed(service, retry_after=failure.retry_after,
                                       error=failure.detail, step_id=step_id)
        elif service in served:
            await health.passed(service, step_id)
        else:
            await health.unproved(service, step_id)
    return (away and failure.service not in served
            and failure.kind is not FailureKind.UNCERTAIN_CHARGE)


class ServiceUse:
    """Which services have served a running step. That it ended well does not say so: it
    may have found its result stored, or had nothing to ask."""

    def __init__(self, step_id: str, stage: str, usage: BodyUsage, rules: BreakerRules) -> None:
        self._step_id, self._stage = step_id, stage
        self._usage, self._rules = usage, rules
        self.store_answered = False
        # Keeps the usage of its calls to itself, as it records them one by one.
        self.paid_calls: PaidCalls | None = None
        self.ocr: OcrOperations | None = None  # the same

    def served(self, made: StageOutput | None = None) -> frozenset[Service]:
        """`made`: the result, if the step made one."""
        served = {Service.OBJECT_STORE} if self.store_answered else set()
        own = STEP_SERVICE.get(self._stage)
        if own is not None and (
                own is Service.AZURE_OCR and self._usage.ocr_pages is not None
                or own is Service.AZURE_OCR and self.ocr is not None and self.ocr.answered
                or own is Service.AZURE_OPENAI and self.paid_calls is not None
                and self.paid_calls.answered
                or own is Service.AZURE_OPENAI and any(
                    call.error_kind is None for call in tuple(self._usage.llm.llm_calls))
                or own is Service.VECTOR_STORE and made is not None and not made.gaps):
            served.add(own)
        return frozenset(served)

    async def report(self, s: AsyncSession) -> None:
        """While the step works, from the renewals of its lease: a test can take hours,
        and the others need not wait for its end once the service has answered."""
        if self._rules.enabled:
            served = self.served()
            for service in needed_services(self._stage):
                if service in served:
                    await HealthRepository(s, self._rules).passed(service, self._step_id)

    async def report_end(self, s: AsyncSession, made: StageOutput | None) -> None:
        """The step is done. `made`: the result, unless it was stored already. Call it
        after all else in the transaction that ends the step, but before `settle_run`: that
        may lock the Batch."""
        if not self._rules.enabled:
            return
        health, served = HealthRepository(s, self._rules), self.served(made)
        for service in needed_services(self._stage):
            if service in served:
                await health.succeeded(service, step_id=self._step_id)
            else:
                await health.unproved(service, self._step_id)


async def stop_waiting_steps(
    session_factory: async_sessionmaker[AsyncSession], resolver: DagResolver,
    rules: BreakerRules,
) -> int:
    """End the steps that have waited for a service for as long as an outage may last, and
    settle their runs. Returns how many."""
    if not rules.enabled:
        return 0
    async with session_factory() as s:
        found = await HealthRepository(s, rules).waited_out()
    stopped = 0
    for step_id, doc_id, _ in found:
        try:
            async with session_factory() as s:
                stopped += await _stop_waiting(s, resolver, step_id, doc_id, rules)
                await s.commit()
        except Exception as exc:  # noqa: BLE001 -- the next round finds it again
            log.error("step.stop_failed", step_id=step_id, doc_id=doc_id, error=repr(exc))
    return stopped


async def _stop_waiting(
    s: AsyncSession, resolver: DagResolver, step_id: str, doc_id: str, rules: BreakerRules
) -> bool:
    steps = StepRepository(s)
    await RegistryRepository(s).lock_document(doc_id)
    if not await steps.lock_queued(step_id):
        return False
    still = await HealthRepository(s, rules).waited_out(step_id)
    step = await steps.get_step(step_id)
    if not still or step is None or step.processing_run_id is None:
        return False  # the service came back
    [(_, _, why)] = still
    await steps.stop_queued(step_id, kind=FailureKind.UNAVAILABLE, error=why)
    if step.stage_name == "ocr":
        await OcrOperationRepository(s).charge_unfinished(
            doc_id, run_id=step.processing_run_id, correlation_id=step.correlation_id)
    await settle_run(s, resolver, step.processing_run_id)
    log.warning("step.outage_too_long", step_id=step_id, doc_id=doc_id,
                stage=step.stage_name, error=why)
    return True
