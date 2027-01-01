"""Requesting and settling Processing runs (E2 spec §4.1, §4.2).

Both work on the caller's transaction, so a step becomes due together with the work
that made it due. Both take the Report's lock first: two requests, or two steps that
finish together, are decided one after the other.

Nothing is published here. A queued row is the durable request for its step."""

from collections.abc import Collection, Mapping
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from fdi.modules.documents.models import StageRun, StageStatus
from fdi.modules.documents.pipeline.planning import (
    ready_steps,
    run_plan,
    waits_for,
    with_effects,
)
from fdi.modules.documents.pipeline.resolver import DagResolver, RunHistory
from fdi.modules.documents.repositories.registry import RegistryRepository
from fdi.modules.documents.repositories.steps import StepRepository

OPEN = frozenset({StageStatus.QUEUED, StageStatus.RUNNING})


class ReportGone(ValueError):
    """The Report was deleted before the request reached it."""

    def __init__(self, doc_id: str) -> None:
        super().__init__(f"no document {doc_id}")


class ReportBusy(ValueError):
    """The Report has an open Processing run, which a limited request may not join."""

    def __init__(self, doc_id: str) -> None:
        super().__init__(f"document {doc_id} is being processed")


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
) -> RequestedRun:
    """Ask for `from_stage` and everything after it, in the Report's open Processing
    run or a new one. `from_stage` runs even when its result is current. An effect starts
    at once if it has its inputs, whatever is being made again before it.

    With `only`, the run covers exactly those steps: nothing after them, and no repair of
    what they need, so the caller checks first that their inputs are current. It is
    always a new run, and `ReportBusy` is raised while another is open: that one would
    go on to steps the request must not start, or never count as complete."""
    if from_stage not in resolver.topological_order():
        raise ValueError(f"unknown stage {from_stage!r}")
    if only is not None and from_stage not in only:
        raise ValueError(f"only {sorted(only)}, which does not include {from_stage!r}")
    registry, steps = RegistryRepository(s), StepRepository(s)
    await registry.lock_document(doc_id)
    document = await registry.get_document(doc_id)
    if document is None:
        raise ReportGone(doc_id)

    run = await steps.open_run(doc_id)
    if run is not None and only is not None:
        raise ReportBusy(doc_id)
    history = await registry.completed_history(doc_id)
    plan = run_plan(resolver, history, from_stage) if only is None else frozenset(only)
    created = run is None
    if run is None:
        run = await steps.create_run(
            doc_id=doc_id, filename=document.filename, from_stage=from_stage,
            plan=_ordered(resolver, plan), requested_by=requested_by, retry_of=retry_of,
            correlation_id=correlation_id,
        )
    else:
        run.plan = _ordered(resolver, plan.union(run.plan))

    attempts = await steps.latest_attempts(run.id)
    open_steps = _open(attempts)
    repairs = set(resolver.repairs(history, from_stage)) if only is None else set()
    if from_stage in open_steps and attempts[from_stage].status == StageStatus.RUNNING:
        await steps.request_rerun(attempts[from_stage])

    # A step behind another pending one would run twice if queued now. It is kept
    # in `requested_steps` until `settle_run` queues it: should the other one fail,
    # nothing else would show that it is owed.
    asked = (repairs | {from_stage}) - open_steps
    due = [name for name in _ordered(resolver, asked)
           if _at_once(resolver, history, name)
           or not waits_for(resolver, name, open_steps | asked)]
    run.requested_steps = _ordered(resolver, asked.union(run.requested_steps) - set(due))
    step_ids = [
        await steps.queue_step(run_id=run.id, doc_id=doc_id, stage=name,
                               correlation_id=correlation_id)
        for name in due
    ]
    await s.flush()
    return RequestedRun(run.id, created, tuple(step_ids))


async def settle_run(s: AsyncSession, resolver: DagResolver, run_id: str) -> tuple[str, ...]:
    """Queue what this run owes now, or close it when nothing is owed or open.
    Returns the ids of the steps it queued."""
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
        run.plan = _ordered(resolver, plan)
    stopped = _stopped(resolver, history, attempts)
    # Asked for by name, so they run even when their result is current.
    asked = {name for name, step in attempts.items() if step.rerun_requested}
    asked = asked.union(run.requested_steps) - open_steps
    at_once = {name for name in asked if _at_once(resolver, history, name)}
    can_run = at_once | {
        name for name in asked
        if not resolver.is_effect(name) and unsettled.isdisjoint(resolver.dependencies(name))}
    can_run.update(ready_steps(resolver, history, plan=plan, open_steps=open_steps,
                               stopped=stopped))
    due = [name for name in _ordered(resolver, can_run)
           if name in at_once or not waits_for(resolver, name, open_steps | can_run)]
    step_ids = [
        await steps.queue_step(run_id=run_id, doc_id=run.doc_id, stage=name,
                               correlation_id=run.correlation_id or "")
        for name in due
    ]
    run.requested_steps = [name for name in run.requested_steps if name not in due]
    if not step_ids and not open_steps:
        gaps = {name: step.gaps for name, step in attempts.items() if step.gaps}
        # A step still asked for here needs an input that could not be made. It
        # stays in `requested_steps`, and the run never counts as complete.
        unfinished = stopped or asked or plan & unsettled
        await steps.close_run(
            run, "stopped" if unfinished else "with_gaps" if gaps else "complete", gaps)
    await s.flush()
    return tuple(step_ids)


def _at_once(resolver: DagResolver, history: RunHistory, name: str) -> bool:
    """Whether a step that was asked for by name starts without waiting for others."""
    return resolver.is_effect(name) and resolver.has_inputs(history, name)


def _ordered(resolver: DagResolver, names: Collection[str]) -> list[str]:
    return [name for name in resolver.topological_order() if name in names]


def _open(attempts: Mapping[str, StageRun]) -> frozenset[str]:
    return frozenset(name for name, step in attempts.items() if step.status in OPEN)


def _stopped(
    resolver: DagResolver, history: RunHistory, attempts: Mapping[str, StageRun]
) -> frozenset[str]:
    """The steps whose last attempt failed on the inputs they still have. One whose
    input was made again since, or that was asked for again, gets another attempt."""

    def has_newer_input(step: StageRun) -> bool:
        began = step.started_at or step.created_at
        return any(history[dep][-1].finished_at > began
                   for dep in resolver.dependencies(step.stage_name) if history.get(dep))

    return frozenset(
        name for name, step in attempts.items()
        if step.status == StageStatus.FAILED and not step.rerun_requested
        and not has_newer_input(step)
    )
