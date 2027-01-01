"""Running one step of a Processing run under a lease (E2 spec §4.3).

A delivery claims its `stage_run` row, works while a `LeaseThread` renews the claim,
and ends by recording the outcome together with the steps it makes due. Every write is
conditional on the lease: a worker that lost it writes nothing more, and whoever holds
the step now does the work.

A message the broker delivers again finds the step claimed and does nothing. A worker
that dies, or cannot record its outcome, leaves the step `running` with a heartbeat that
goes stale; `sweep_lost_steps` finds it, and the next attempt reuses a result that was
already stored."""

import asyncio
import uuid
from collections.abc import Awaitable, Callable, Mapping
from functools import partial
from typing import Final, cast

import structlog
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from fdi.infrastructure.db.errors import connection_failed
from fdi.infrastructure.storage.artifact_store import ArtifactStore
from fdi.modules.documents.models import StageStatus
from fdi.modules.documents.pipeline.effects import EffectAccess, is_effect, reuses_result
from fdi.modules.documents.pipeline.failures import (
    DEFAULT_RULES,
    Failure,
    FailureKind,
    RetryRules,
    StepFailure,
    classify,
)
from fdi.modules.documents.pipeline.leavings import remove_leavings
from fdi.modules.documents.pipeline.planning import must_wait
from fdi.modules.documents.pipeline.registry import StageRegistry
from fdi.modules.documents.pipeline.resolver import DagResolver, RunHistory
from fdi.modules.documents.pipeline.run import (
    PAID_STAGES,
    SAVED_ANSWER_STAGES,
    BodyUsage,
    StageOutput,
    body_services,
    execute_body,
    record_usage,
    stage_input,
    stored_output,
)
from fdi.modules.documents.ports.ocr import OcrClient
from fdi.modules.documents.repositories.registry import RegistryRepository
from fdi.modules.documents.repositories.steps import ClaimedStep, StepRepository
from fdi.modules.documents.services.lost_results import lost_results, not_paid_again
from fdi.modules.documents.services.ocr_operations import (
    DEFAULT_OCR_SETTINGS,
    OcrOperations,
    OcrSettings,
)
from fdi.modules.documents.services.outages import ServiceUse, must_wait_for_service
from fdi.modules.documents.services.paid_calls import (
    DEFAULT_SETTINGS,
    PaidCalls,
    PaidCallSettings,
)
from fdi.modules.documents.services.processing import OPEN, settle_run
from fdi.modules.documents.services.retries import fail_step, last_attempt_for
from fdi.modules.jobs import LeaseLost, LeaseThread
from fdi.observability.sentry import capture_failure

log = structlog.get_logger(__name__)

RECORD_RETRY_SECONDS: Final = 1.0

# The one lane every step runs in.
LANE: Final = "celery"


async def run_step(
    step_id: str, *, session_factory: async_sessionmaker[AsyncSession], store: ArtifactStore,
    registry: StageRegistry, resolver: DagResolver, services: Mapping[str, object],
    database_url: str, lease_seconds: int, azure_model: str = "",
    running_limit: int | None = None, rules: RetryRules = DEFAULT_RULES,
    paid_settings: PaidCallSettings = DEFAULT_SETTINGS,
    ocr_settings: OcrSettings = DEFAULT_OCR_SETTINGS,
) -> tuple[str, ...]:
    """Deliver one queued step. Returns the ids of the steps its end made due; () when
    it was not this delivery's to run, or its lease was lost.

    With `running_limit` steps running already it is given back. The dispatcher keeps to
    the same limit, but after an outage more messages wait than it allows at once.

    A body that fails is an outcome, recorded and logged, not raised: `rules` say whether
    and when it is tried again. What is raised is a failure to claim the step or to record
    how it ended."""
    async with session_factory() as s:
        queued = await StepRepository(s).get_step(step_id)
    if queued is None or queued.status != StageStatus.QUEUED:
        return ()
    stage = registry.get(queued.stage_name)
    usage = BodyUsage()
    svcs = await body_services(stage.name, services, usage)
    token = str(uuid.uuid4())
    if is_effect(stage):
        svcs |= EffectAccess(
            session_factory, store,
            lambda s: StepRepository(s).check_lease(step_id, token)).as_services()

    # One short transaction under the Report's lock: no other step can start or finish
    # between the checks, the claim and the key. Locks in this order: the Report, the
    # step's row, the claims of the lane. Whoever holds the last waits for nothing more.
    # (A step that ends takes its services' rows after its own: `repositories/health.py`.)
    async with session_factory() as s:
        registered, steps = RegistryRepository(s), StepRepository(s)
        await registered.lock_document(queued.doc_id)
        if await _must_wait(steps, resolver, step_id):
            # This message is used up. Without another the step would wait out the
            # resend time after the other one has finished.
            await steps.unsend(step_id)
            await s.commit()
            log.info("step.waiting", step_id=step_id, doc_id=queued.doc_id, stage=stage.name)
            return ()
        if not await steps.lock_queued(step_id):
            return ()
        if await must_wait_for_service(s, step_id, stage.name, rules.breakers):
            await steps.unsend(step_id)  # as above
            await s.commit()
            log.info("step.service_away", step_id=step_id, doc_id=queued.doc_id,
                     stage=stage.name)
            return ()
        if running_limit is not None:
            await steps.lock_claims(LANE)
            if await steps.count_running() >= running_limit:
                await steps.unsend(step_id)  # as above
                await s.commit()
                log.info("step.no_place", step_id=step_id, doc_id=queued.doc_id,
                         stage=stage.name)
                return ()
        use = ServiceUse(step_id, stage.name, usage, rules.breakers)
        lease = LeaseThread(partial(_renew, step_id, token, use),
                            database_url=database_url, lease_seconds=lease_seconds)
        step = await steps.claim(step_id, token)
        if step is None:
            return ()
        history = await registered.completed_history(step.doc_id)
        if problem := _input_problem(resolver, history, step.stage):
            await fail_step(s, resolver, step, problem, token=token, rules=rules)
            due = await settle_run(s, resolver, step.run_id)
            await s.commit()
            return due
        only_stored = (stage.name in PAID_STAGES
                       and stage.name in await not_paid_again(steps, step.run_id))
        source = await stage_input(
            s, stage, step.doc_id, history, svcs, run_id=step_id,
            retry_run=None if only_stored else await _retry_run(steps, step))
        await steps.record_input(step_id, token, stage_version=stage.version,
                                 input_hash=source.input_hash)
        last_for = (await last_attempt_for(steps, step.run_id, stage.name, rules)
                    if stage.name in SAVED_ANSWER_STAGES else frozenset())
        await s.commit()

    async def still_ours() -> None:
        # The result is made, and may be paid for: worth waiting for the database.
        # In another thread, because this loop may hold a lock the renewal waits for.
        await asyncio.to_thread(lease.wait_until_safe)

    if stage.name == "ocr" and (client := svcs.get("ocr")) is not None:
        svcs["ocr"] = use.ocr = OcrOperations(
            cast(OcrClient, client), lease, step, token=token, azure_model=azure_model,
            rules=rules, settings=ocr_settings)
        usage.counts_ocr = False
    svcs["still_ours"] = lease.check
    ending = _Ending(step, token, lease, resolver, usage, azure_model, rules, use)
    try:
        with lease:
            try:
                lease.check()  # not `still_ours`: no paid work starts in doubt
                made = None
                output = await stored_output(store, stage, source.key)
                use.store_answered = True
                if not reuses_result(stage):
                    output = None
                if output is None and stage.name in SAVED_ANSWER_STAGES:
                    paid = PaidCalls(lease, step, token=token, last_attempt_for=last_for,
                                     may_pay=not only_stored,
                                     tells_outages=rules.breakers.enabled,
                                     settings=paid_settings)
                    await asyncio.to_thread(paid.load)
                    svcs["paid_calls"] = use.paid_calls = paid
                    only_stored = only_stored and not paid.has_answers
                if output is None and only_stored:
                    raise StepFailure(
                        FailureKind.MISSING_INPUT,
                        f"{stage.name} has no stored result for its input, which was made "
                        f"again, and is paid for only when somebody asks for it")
                if output is None:
                    made = output = await execute_body(
                        stage, source, doc_id=step.doc_id, run_id=step_id,
                        correlation_id=step.correlation_id or None,
                        session_factory=session_factory, store=store, services=svcs,
                        usage=usage, before_store=still_ours)
            except LeaseLost:
                raise
            except Exception as exc:
                log.exception("step.failed", step_id=step_id, doc_id=step.doc_id,
                              stage=step.stage, attempt=step.attempt)
                capture_failure(exc)
                return await ending.failed(*await _explain(exc, stage.name, store, history,
                                                           source.artifacts))
            await still_ours()
            return await ending.finished(output, source.key, made=made)
    except LeaseLost as exc:
        log.warning("step.lease_lost", step_id=step_id, doc_id=step.doc_id, stage=step.stage,
                    reason=str(exc))
        await remove_leavings(stage, step.doc_id, session_factory=session_factory, store=store,
                              services=svcs)
        return ()


async def _retry_run(steps: StepRepository, step: ClaimedStep) -> str | None:
    """The step's Processing run if that is a Retry, which fills gaps."""
    run = await steps.get_run(step.run_id)
    return run.id if run is not None and run.retry_of is not None else None


async def _renew(step_id: str, token: str, use: ServiceUse, s: AsyncSession) -> None:
    await StepRepository(s).renew(step_id, token)
    await use.report(s)


async def _must_wait(steps: StepRepository, resolver: DagResolver, step_id: str) -> bool:
    """Whether a step before this one was asked for after this one was queued. This one
    stays queued: started now, it would run again once the other has finished."""
    step = await steps.get_step(step_id)
    if step is None or step.processing_run_id is None:
        return False  # the claim finds nothing
    attempts = await steps.latest_attempts(step.processing_run_id)
    return must_wait(resolver, step.stage_name,
                     [name for name, other in attempts.items() if other.status in OPEN])


async def _explain(
    exc: Exception, stage: str, store: ArtifactStore, history: RunHistory,
    inputs: Mapping[str, str],
) -> tuple[Failure, frozenset[str]]:
    """What kind of failure this is, and which results the step needed are gone."""
    failure = classify(exc, stage)
    if failure.kind is not FailureKind.MISSING_INPUT:
        return failure, frozenset()
    try:
        return failure, await lost_results(store, history, inputs, exc)
    except Exception as unknown:  # noqa: BLE001 -- the store went away: ask it next time
        return classify(unknown, stage), frozenset()


def _input_problem(resolver: DagResolver, history: RunHistory, stage: str) -> Failure | None:
    """Why the step cannot be made from what its dependencies hold now. Nothing that
    could change this is pending, or the step would be waiting. An effect uses an input
    that is out of date: Reports read long ago must be correctable, and to make it again
    could cost money nobody asked to spend."""
    missing = [d for d in resolver.dependencies(stage)
               if not history.get(d) and not resolver.is_effect(d)]
    if missing:
        return Failure(FailureKind.MISSING_INPUT, None, None,
                       f"{stage} needs {', '.join(missing)}, which has no completed run")
    if resolver.is_effect(stage):
        return None
    unsettled = resolver.unsettled(history)
    outdated = [d for d in resolver.dependencies(stage) if d in unsettled]
    if outdated:
        return Failure(FailureKind.OUTDATED_INPUT, None, None,
                       f"{stage} needs {', '.join(outdated)}, whose result is out of date")
    return None


class _Ending:
    """Records how a claimed step ended, with its charges and the steps that are due
    now, in one transaction on the lease's thread."""

    def __init__(
        self, step: ClaimedStep, token: str, lease: LeaseThread, resolver: DagResolver,
        usage: BodyUsage, azure_model: str, rules: RetryRules, use: ServiceUse,
    ) -> None:
        self._step, self._token, self._lease = step, token, lease
        self._resolver, self._usage, self._azure_model = resolver, usage, azure_model
        self._rules, self._use = rules, use
        self._due: tuple[str, ...] = ()

    async def finished(
        self, output: StageOutput, artifact_key: str, *, made: StageOutput | None
    ) -> tuple[str, ...]:
        async def end(s: AsyncSession) -> bool:
            new = await StepRepository(s).finish(
                self._step.id, self._token, output_hash=output.output_hash,
                artifact_key=artifact_key, gaps=output.gaps)
            if new and self._use.ocr is not None:
                await self._use.ocr.collected(s)
            return new

        return await self._record(end, lambda s: self._use.report_end(s, made))

    async def failed(self, failure: Failure, lost: frozenset[str]) -> tuple[str, ...]:
        return await self._record(lambda s: fail_step(
            s, self._resolver, self._step, failure, token=self._token, rules=self._rules,
            lost=lost, served=self._use.served()))

    async def _record(
        self, end: Callable[[AsyncSession], Awaitable[bool]],
        last: Callable[[AsyncSession], Awaitable[None]] | None = None,
    ) -> tuple[str, ...]:
        async def write(s: AsyncSession) -> None:
            await RegistryRepository(s).lock_document(self._step.doc_id)
            if not await end(s):
                return  # an earlier try was committed, and `_due` is what it queued
            await record_usage(
                s, self._usage, doc_id=self._step.doc_id, run_id=self._step.id,
                correlation_id=self._step.correlation_id or None, azure_model=self._azure_model)
            self._due = await settle_run(s, self._resolver, self._step.run_id)
            if last is not None:
                await last(s)

        while True:
            # Tried once more after the lease stops being safe. The row decides, and a
            # commit whose reply was lost can itself be why the renewals stopped.
            last_try = not self._lease.safe()
            try:
                # In another thread: this loop may hold the lock that `write` waits for.
                await asyncio.to_thread(self._lease.run, write)
                return self._due
            except Exception as exc:
                if last_try or not connection_failed(exc):
                    raise
                log.warning("step.record_retry", step_id=self._step.id, error=repr(exc))
                await asyncio.sleep(RECORD_RETRY_SECONDS)
