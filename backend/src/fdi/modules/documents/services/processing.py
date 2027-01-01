"""Requesting and settling Processing runs (E2 spec §4.1, §4.2).

Both work on the caller's transaction, so a step becomes due together with the work
that made it due. Both take the Report's lock first: two requests, or two steps that
finish together, are decided one after the other.

Nothing is published here. A queued row is the durable request for its step."""

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Final

from sqlalchemy.ext.asyncio import AsyncSession

from fdi.modules.documents.domain.batch import BatchStatus
from fdi.modules.documents.domain.health import PAID_STAGES
from fdi.modules.documents.models import ProcessingRun, StageRun, StageStatus
from fdi.modules.documents.pipeline.failures import FailureKind
from fdi.modules.documents.pipeline.planning import (
    ready_steps,
    run_plan,
    waits_for,
    with_effects,
)
from fdi.modules.documents.pipeline.resolver import DagResolver, RunHistory
from fdi.modules.documents.repositories.batches import BatchRepository
from fdi.modules.documents.repositories.ocr import OcrOperationRepository
from fdi.modules.documents.repositories.registry import RegistryRepository
from fdi.modules.documents.repositories.steps import StepRepository
from fdi.modules.documents.services.lost_results import allow_paying, not_paid_again

OPEN = frozenset({StageStatus.QUEUED, StageStatus.RUNNING})

# The last step of search and of the figures: with either one, a Report is of use.
_USED: Final = ("index", "facts")


class ReportGone(ValueError):
    """The Report was deleted before the request reached it."""

    def __init__(self, doc_id: str) -> None:
        super().__init__(f"no document {doc_id}")


class ReportBusy(ValueError):
    """The Report has an open Processing run, which this request may not join."""

    def __init__(self, doc_id: str) -> None:
        super().__init__(f"document {doc_id} is being processed")


_WHY: Final = {
    BatchStatus.DRAFT: "has not started", BatchStatus.PAUSED: "is paused",
    BatchStatus.RUNNING: "is running",
    BatchStatus.FINISHED: "has just finished"}


class HeldByBatch(ValueError):
    """The Report is in a Batch, and this request is not that Batch's: it waits there, as the
    Batch has not started or is paused, or the request would spend the Batch's money. The
    text is for everyone."""

    def __init__(self, name: str, status: BatchStatus, *, would_pay: bool = False) -> None:
        self.name = name
        super().__init__(f'The Report is part of the Batch "{name}", which {_WHY[status]}'
                         + (" and would have to pay for this" if would_pay else ""))


class NoSuchRun(ValueError):
    """The run to retry does not exist, or is another Report's."""

    def __init__(self, doc_id: str, run_id: str) -> None:
        super().__init__(f"document {doc_id} has no Processing run {run_id}")


@dataclass(frozen=True)
class RequestedRun:
    """`created` is False when the request joined a run that was already open.
    `step_ids` are the steps this request queued: none when they already were."""

    run_id: str
    created: bool
    step_ids: tuple[str, ...]


async def request_processing(
    s: AsyncSession,
    resolver: DagResolver,
    *,
    doc_id: str,
    from_stage: str,
    requested_by: str | None = None,
    correlation_id: str = "",
    retry_of: str | None = None,
    only: Collection[str] | None = None,
    batch_id: str | None = None,
) -> RequestedRun:
    """Ask for `from_stage` and everything after it, in the Report's open Processing
    run or a new one. `from_stage` runs even when its result is current. An effect starts
    at once if it has its inputs, whatever is being made again before it. If the step
    waits for its next attempt it is due at once, and has all its attempts again.

    With `retry_of`, the Processing run somebody retries, the run is a Retry: a step it
    covers whose result has gaps asks again for what is missing (`pipeline/filling.py`),
    which without it is left as it is. Requests of one Retry share its run. `ReportBusy` is
    raised while another run is open, as that one would not fill anything, and `NoSuchRun`
    if `retry_of` is no run of this Report.

    If such a request is for `ocr`, the PDF may be sent to Azure again although that was paid
    for without a result: only then, so the person must have seen the cost.

    With `only`, the run covers exactly those steps: nothing after them, and no repair of
    what they need, so the caller checks first that their inputs are current. It is
    always a new run, and `ReportBusy` is raised while another is open: that one would
    go on to steps the request must not start, or never count as complete.

    With `batch_id` the run is that Batch's (`services/batches.py`). It is a new one too, but
    for a Retry, which belongs to the one the Batch has open.
    `HeldByBatch` is raised while the open run is one that its Batch holds back, whoever
    asks: joining it would look accepted, and start nothing. Also if it is a running Batch's
    and the request adds a step that costs money to what that is still to make."""
    if from_stage not in resolver.topological_order():
        raise ValueError(f"unknown stage {from_stage!r}")
    if only is not None and from_stage not in only:
        raise ValueError(f"only {sorted(only)}, which does not include {from_stage!r}")
    registry, steps = RegistryRepository(s), StepRepository(s)
    await registry.lock_document(doc_id)
    document = await registry.get_document(doc_id, fresh=True)  # deleted while we waited?
    if document is None:
        raise ReportGone(doc_id)
    if retry_of is not None:
        retried = await steps.get_run(retry_of)
        if retried is None or retried.doc_id != doc_id:
            raise NoSuchRun(doc_id, retry_of)

    run = await steps.open_run(doc_id)
    same_retry = (run is not None and retry_of is not None and run.retry_of is not None
                  and run.batch_id == batch_id)
    if not same_retry:
        await refuse_if_held(s, run)
    if run is not None and (only is not None or not same_retry and (
            batch_id is not None or retry_of is not None)):
        raise ReportBusy(doc_id)
    history = await registry.completed_history(doc_id)
    plan = run_plan(resolver, history, from_stage) if only is None else frozenset(only)
    if run is not None and run.batch_id is not None and not same_retry:
        await _refuse_to_spend(s, resolver, run, history, plan)
    created = run is None
    if run is None:
        run = await steps.create_run(
            doc_id=doc_id, filename=document.filename, from_stage=from_stage,
            plan=resolver.ordered(plan), requested_by=requested_by, retry_of=retry_of,
            correlation_id=correlation_id, batch_id=batch_id,
        )
    else:
        run.plan = resolver.ordered(plan.union(run.plan))
        await allow_paying(steps, run.id, plan)

    if retry_of is not None and from_stage == "ocr":  # also if it joins an open Retry
        await OcrOperationRepository(s).allow_repeat(doc_id)

    attempts = await steps.latest_attempts(run.id)
    open_steps = _open(attempts)
    repairs = set(resolver.repairs(history, from_stage)) if only is None else set()
    if from_stage in open_steps and attempts[from_stage].status == StageStatus.RUNNING:
        await steps.request_rerun(attempts[from_stage])
    for name in open_steps & (repairs | {from_stage}):
        await steps.make_due(attempts[name])

    # A step behind another pending one would run twice if queued now. It is kept
    # in `requested_steps` until `settle_run` queues it: should the other one fail,
    # nothing else would show that it is owed.
    asked = (repairs | {from_stage}) - open_steps
    due = [name for name in resolver.ordered(asked)
           if _at_once(resolver, history, name)
           or not waits_for(resolver, name, open_steps | asked)]
    run.requested_steps = resolver.ordered(asked.union(run.requested_steps) - set(due))
    step_ids = [
        await steps.queue_step(run_id=run.id, doc_id=doc_id, stage=name,
                               correlation_id=correlation_id)
        for name in due
    ]
    await s.flush()
    return RequestedRun(run.id, created, tuple(step_ids))


async def refuse_if_held(s: AsyncSession, run: ProcessingRun | None) -> None:
    """Raises `HeldByBatch` if a Batch holds the Report's open run back."""
    if run is not None and run.batch_id is not None and (
            batch := await BatchRepository(s).holding(run.batch_id)) is not None:
        raise HeldByBatch(batch.name, batch.status)


async def _refuse_to_spend(
    s: AsyncSession, resolver: DagResolver, run: ProcessingRun, history: RunHistory,
    asked: Collection[str],
) -> None:
    """Raises `HeldByBatch` if the steps `asked` for would have this Batch pay for one it is
    not to pay for anyway. One that has a result counts as such even if it is still to run:
    the Batch may keep that result (`kept_result`), and the request would be forgotten."""
    steps = StepRepository(s)
    pays_for = (await steps_due(steps, resolver, run, history)
                - await not_paid_again(steps, run.id) - history.keys())
    if PAID_STAGES.intersection(asked) - pays_for:
        batch = await BatchRepository(s).get(run.batch_id or "")
        assert batch is not None  # a run refers to it
        raise HeldByBatch(batch.name, batch.status, would_pay=True)


async def settle_run(s: AsyncSession, resolver: DagResolver, run_id: str) -> tuple[str, ...]:
    """Queue what this run owes now, or close it when nothing is owed or open, and with it
    its Batch if that was its last. Returns the ids of the steps it queued. Call it after
    everything else that takes a lock (`repositories/batches.py`)."""
    registry, steps = RegistryRepository(s), StepRepository(s)
    run = await steps.get_run(run_id)
    if run is not None and run.doc_id is not None:
        await registry.lock_document(run.doc_id)
        run = await steps.get_run(run_id)  # it may have been closed while we waited
    if run is None or run.finished_at is not None:
        return ()
    if run.doc_id is None:  # its Report was deleted
        await steps.close_run(run, "cancelled")
        return ()

    history = await registry.completed_history(run.doc_id)
    attempts = await steps.latest_attempts(run_id)
    unsettled = resolver.unsettled(history)
    plan, open_steps = with_effects(resolver, run.plan), _open(attempts)
    if not plan <= set(run.plan):
        run.plan = resolver.ordered(plan)
    stopped = await _stopped(steps, run_id, resolver, history, attempts)
    # Asked for by name, so they run even when their result is current.
    asked = {name for name, step in attempts.items() if step.rerun_requested}
    asked = asked.union(run.requested_steps) - open_steps
    at_once = {name for name in asked if _at_once(resolver, history, name)}
    can_run = at_once | {
        name for name in asked
        if not resolver.is_effect(name) and unsettled.isdisjoint(resolver.dependencies(name))}
    can_run.update(ready_steps(resolver, history, plan=plan, open_steps=open_steps,
                               stopped=stopped))
    due = [name for name in resolver.ordered(can_run)
           if name in at_once or not waits_for(resolver, name, open_steps | can_run)]
    step_ids = [
        await steps.queue_step(run_id=run_id, doc_id=run.doc_id, stage=name,
                               correlation_id=run.correlation_id or "")
        for name in due
    ]
    run.requested_steps = [name for name in run.requested_steps if name not in due]
    if not step_ids and not open_steps:
        # A step still asked for here needs an input that could not be made. It
        # stays in `requested_steps`, and the run never counts as complete.
        unfinished = stopped | asked | plan & unsettled
        gaps = _gaps(attempts, stopped, unfinished)
        if unfinished and not _usable(history):
            await steps.close_run(run, "stopped", gaps)
        else:
            await steps.close_run(run, "with_gaps" if gaps else "complete", gaps)
    await s.flush()
    return tuple(step_ids)


async def steps_due(
    steps: StepRepository, resolver: DagResolver, run: ProcessingRun, history: RunHistory
) -> frozenset[str]:
    """Every step `run` is still to make, now or once its inputs are there."""
    attempts = await steps.latest_attempts(run.id)
    stopped = await _stopped(steps, run.id, resolver, history, attempts)
    owed = with_effects(resolver, run.plan) & resolver.unsettled(history) - stopped
    return owed.union(run.requested_steps, _open(attempts))


def _usable(history: RunHistory) -> bool:
    """Whether the Report can be searched or has figures, from this run or an earlier one.
    Both steps say so as a gap when they ended without any."""
    return any(history.get(name) and not history[name][-1].gaps for name in _USED)


def _gaps(
    attempts: Mapping[str, StageRun], stopped: Collection[str], unfinished: Collection[str]
) -> dict[str, object]:
    """What is missing, by step. For everyone who may see the Report: kinds, no errors."""
    gaps: dict[str, object] = {
        name: step.gaps for name, step in attempts.items()
        if step.status == StageStatus.DONE and step.gaps}
    gaps |= {name: {"not_made": True} for name in unfinished}
    return gaps | {name: {"stopped": attempts[name].error_kind} for name in stopped}


def _at_once(resolver: DagResolver, history: RunHistory, name: str) -> bool:
    """Whether a step that was asked for by name starts without waiting for others."""
    return resolver.is_effect(name) and resolver.has_inputs(history, name)


def _open(attempts: Mapping[str, StageRun]) -> frozenset[str]:
    return frozenset(name for name, step in attempts.items() if step.status in OPEN)


async def _stopped(
    steps: StepRepository, run_id: str, resolver: DagResolver, history: RunHistory,
    attempts: Mapping[str, StageRun],
) -> frozenset[str]:
    """The steps whose last attempt failed on the inputs they still have. One whose
    input was made again since, or that was asked for again, gets another attempt. So does
    one that never began because an input was out of date, once that is current."""
    failed = [step for step in attempts.values()
              if step.status == StageStatus.FAILED and not step.rerun_requested
              and step.error_kind != FailureKind.OUTDATED_INPUT]
    if not failed:
        return frozenset()
    not_again = await not_paid_again(steps, run_id)

    def has_newer_input(step: StageRun) -> bool:
        began = step.started_at or step.created_at
        return any(history[dep][-1].finished_at > began
                   for dep in resolver.dependencies(step.stage_name) if history.get(dep))

    return frozenset(
        step.stage_name for step in failed
        if step.stage_name in not_again or not has_newer_input(step))
