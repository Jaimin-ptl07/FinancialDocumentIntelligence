"""Batches (E2 spec §4.1, §4.2): an admin gathers Reports, starts them together, and may
pause and resume them.

Each Report in a Batch has a Processing run of it, whose first steps are queued from the
start. While the Batch is a draft or paused they stay in the queue (`held_back` in
`repositories/batches.py`), so a pause or a restart loses nothing.

Every function works on the caller's transaction and locks Reports first, in the order of
their ids, and the Batch last. So a Report that ends and one that is added at the same
moment cannot miss each other: either the Batch has finished, and the Report is refused, or
it goes on with the new one."""

import uuid
from collections.abc import Collection
from dataclasses import dataclass
from decimal import ROUND_UP, Decimal
from typing import Final

from sqlalchemy.ext.asyncio import AsyncSession

from fdi.modules.documents.domain.batch import BatchStatus, PauseReason
from fdi.modules.documents.models import ProcessingBatch, StageStatus
from fdi.modules.documents.pipeline.failures import FailureKind
from fdi.modules.documents.pipeline.filling import can_be_filled
from fdi.modules.documents.pipeline.planning import run_plan
from fdi.modules.documents.pipeline.resolver import DagResolver, RunHistory
from fdi.modules.documents.pipeline.run import SAVED_ANSWER_STAGES
from fdi.modules.documents.repositories.batches import BatchRepository
from fdi.modules.documents.repositories.registry import RegistryRepository
from fdi.modules.documents.repositories.steps import StepRepository
from fdi.modules.documents.services.processing import (
    HeldByBatch,
    refuse_if_held,
    request_processing,
    settle_run,
)
from fdi.modules.documents.services.report_retry import (
    AcceptedCost,
    Retry,
    retry_processing,
)
from fdi.modules.documents.services.report_statuses import ReportStatuses
from fdi.modules.documents.services.spending import batch_room

_FINISHED: Final = "The Batch has finished and takes no more Reports."
_IS: Final = {BatchStatus.DRAFT: "has not started", BatchStatus.RUNNING: "is running",
              BatchStatus.PAUSED: "is paused", BatchStatus.FINISHED: "has finished"}


class NoSuchBatch(ValueError):
    def __init__(self, batch_id: str) -> None:
        super().__init__(f"no Batch {batch_id}")


class NoSuchReport(ValueError):
    """The Report is not in the Batch."""

    def __init__(self, doc_id: str) -> None:
        super().__init__(f"the Batch has no Report {doc_id}")


class BatchRefused(ValueError):
    """The Batch is not in a state that allows this. The text is for the admin."""


class LimitReached(BatchRefused):
    """The Batch has no room under its spending limit to go on with."""

    def __init__(self, *, limit: Decimal, room: Decimal, to: str) -> None:
        # Rounded up: the amount that is named must be enough.
        used = f"INR {(limit - room).quantize(Decimal('0.01'), ROUND_UP):,}"
        super().__init__(
            f"The Batch has used {used} of its limit of INR {limit:,.2f}, with the PDFs that "
            f"are being read now. Raise the limit to more than {used} to {to}.")


@dataclass(frozen=True)
class Refused:
    """A Report that was not added, and why, in plain words."""

    doc_id: str
    reason: str


@dataclass(frozen=True)
class Added:
    doc_ids: tuple[str, ...]
    refused: tuple[Refused, ...]
    running: bool  # whether the Batch is, so that they are processed now


async def create_batch(
    s: AsyncSession, *, name: str, owner_id: str, spending_limit_inr: Decimal
) -> str:
    batch_id = str(uuid.uuid4())
    await BatchRepository(s).create(
        batch_id, name=name, owner_id=owner_id, spending_limit_inr=spending_limit_inr)
    return batch_id


async def change_batch(
    s: AsyncSession, batch_id: str, *, name: str | None, spending_limit_inr: Decimal | None
) -> None:
    batch = await _locked(s, batch_id)
    if name is not None:
        batch.name = name
    if spending_limit_inr is not None:
        batch.spending_limit_inr = spending_limit_inr
    await s.flush()


async def start_batch(s: AsyncSession, batch_id: str) -> None:
    batches = BatchRepository(s)
    batch = await _locked(s, batch_id)
    _expect(batch, BatchStatus.DRAFT, "can be started")
    if not await batches.open_runs(batch_id):
        raise BatchRefused("The Batch has no Report to process.")
    await batches.start_now(batch)


async def pause_batch(s: AsyncSession, batch_id: str) -> None:
    """No further step starts. One that asks a model stops after the call it is in and is
    queued again; any other that is running finishes."""
    batch = await _locked(s, batch_id)
    _expect(batch, BatchStatus.RUNNING, "can be paused")
    await BatchRepository(s).pause_now(batch, PauseReason.PERSON)


async def resume_batch(s: AsyncSession, batch_id: str) -> None:
    """Refused at the spending limit, whoever paused the Batch: it would stop at once."""
    batch = await _locked(s, batch_id)
    _expect(batch, BatchStatus.PAUSED, "can be resumed")
    await _expect_room(s, batch, to="resume it")
    await BatchRepository(s).start_now(batch)


async def add_upload_to_batch(
    s: AsyncSession, resolver: DagResolver, batch_id: str, *, doc_id: str, requested_by: str,
    correlation_id: str = "",
) -> bool:
    """Have a Report that was just uploaded processed in the Batch. Whether the Batch is
    running, so that it is processed now."""
    await request_processing(
        s, resolver, doc_id=doc_id, from_stage="ocr", requested_by=requested_by,
        correlation_id=correlation_id, batch_id=batch_id)
    return _is_running(await _locked(s, batch_id))


async def add_reports(
    s: AsyncSession, resolver: DagResolver, batch_id: str, doc_ids: Collection[str], *,
    requested_by: str, correlation_id: str = "",
) -> Added:
    """Have the Batch make what these Reports lack: a step that is unfinished, stopped or
    has gaps, with what follows it. What is finished is not made again, whatever prompt,
    model or version it was made with. A Report that lacks nothing, or is being processed,
    is refused."""
    if await BatchRepository(s).get(batch_id) is None:  # before anything refers to it
        raise NoSuchBatch(batch_id)
    registry, asked = RegistryRepository(s), sorted(set(doc_ids))
    for doc_id in asked:
        await registry.lock_document(doc_id)
    added: list[str] = []
    refused: list[Refused] = []
    for doc_id in asked:
        reason = await _add(s, resolver, batch_id, doc_id, requested_by=requested_by,
                            correlation_id=correlation_id)
        if reason is None:
            added.append(doc_id)
        else:
            refused.append(Refused(doc_id, reason))
    running = _is_running(await _locked(s, batch_id))
    return Added(tuple(added), tuple(refused), running)


async def retry_report(
    s: AsyncSession, resolver: DagResolver, statuses: ReportStatuses, batch_id: str,
    doc_id: str, *, user_id: str, accepted: AcceptedCost, correlation_id: str = "",
) -> Retry:
    """A Retry that the Batch pays for. One that has finished runs again until it ends, and a
    paused one stays paused. A finished one without room under its limit is not opened again,
    unless the Retry costs nothing. That what it costs may not fit is no reason to refuse: the
    Batch stops when it gets there, and keeps what it has by then. Unlike what a Batch fills by
    itself, it also asks a prompt or model that has changed since for all of a step: the person
    was told what that costs."""
    batches = BatchRepository(s)
    if await batches.get(batch_id) is None:
        raise NoSuchBatch(batch_id)
    if not await batches.has_report(batch_id, doc_id):
        raise NoSuchReport(doc_id)
    retry = await retry_processing(
        s, resolver, statuses, doc_id=doc_id, user_id=user_id, accepted=accepted,
        correlation_id=correlation_id, batch_id=batch_id)
    if retry.steps:
        batch = await _locked(s, batch_id)
        if batch.status == BatchStatus.FINISHED:
            if retry.cost.paid:
                await _expect_room(s, batch, to="retry the Report")
            await batches.start_now(batch)
    return retry


async def remove_report(s: AsyncSession, batch_id: str, doc_id: str) -> None:
    """Only from a Batch that has not started. The Report itself stays."""
    await RegistryRepository(s).lock_document(doc_id)
    steps = StepRepository(s)
    run = await steps.open_run(doc_id)
    batch = await _locked(s, batch_id)
    _expect(batch, BatchStatus.DRAFT, "lets a Report go")
    if run is None or run.batch_id != batch_id:
        raise NoSuchReport(doc_id)
    await steps.remove_run(run)


async def check_batch_open(s: AsyncSession, batch_id: str) -> None:
    """Raises unless the Batch takes Reports now. That is asked again under its lock: this
    is for refusing an upload before its file is stored."""
    batch = await BatchRepository(s).get(batch_id)
    if batch is None:
        raise NoSuchBatch(batch_id)
    if batch.status == BatchStatus.FINISHED:
        raise BatchRefused(_FINISHED)


async def _add(
    s: AsyncSession, resolver: DagResolver, batch_id: str, doc_id: str, *, requested_by: str,
    correlation_id: str,
) -> str | None:
    """Queue what the Report lacks in a run of the Batch, or say why not."""
    registry, steps = RegistryRepository(s), StepRepository(s)
    document = await registry.get_document(doc_id, fresh=True)
    if document is None:
        return "There is no such Report."
    run = await steps.open_run(doc_id)
    if run is not None and run.batch_id == batch_id:
        return "The Report is in this Batch already."
    try:
        await refuse_if_held(s, run)
    except HeldByBatch as exc:
        return f'The Report is in the Batch "{exc.name}", which holds it back.'
    if run is not None:
        return "The Report is being processed."
    history = await registry.completed_history(doc_id)
    stopped = {name for name, last in (await registry.latest_runs(doc_id)).items()
               if last.status == StageStatus.FAILED
               and last.error_kind != FailureKind.OUTDATED_INPUT}
    missing, asked = what_is_missing(
        resolver, history, stopped=stopped,
        plans=(await registry.processing_plans([doc_id])).get(doc_id, ()))
    if not missing and not asked:
        return "Nothing is missing in the Report."
    starts = resolver.ordered(missing | asked)
    plan = frozenset[str]().union(*(run_plan(resolver, history, name) for name in starts))
    run = await steps.create_run(
        doc_id=doc_id, filename=document.filename, from_stage=starts[0],
        plan=resolver.ordered(plan), requested_by=requested_by, correlation_id=correlation_id,
        batch_id=batch_id)
    run.requested_steps = resolver.ordered(asked)
    await settle_run(s, resolver, run.id)
    return None


def what_is_missing(
    resolver: DagResolver, history: RunHistory, *, plans: Collection[Collection[str]],
    stopped: Collection[str] = (),
) -> tuple[frozenset[str], frozenset[str]]:
    """The steps with no current result, and those that have one and must be asked for by
    name: it has gaps that can be filled, or is older than an attempt that `stopped`. Not
    `ocr`, which is paid for by the page, if it has any result.

    `plans`: what each Processing run of the Report covered. An effect that never ran counts
    only if a run was to do it: older Reports were filed and had their figures stored
    without it."""
    planned = {step for plan in plans for step in plan}
    missing = frozenset(
        name for name in resolver.unsettled(history)
        # `ping` has neither: it checks the queue and is no part of reading a Report.
        if (resolver.dependencies(name) or resolver.successors(name))
        and (not resolver.is_effect(name) or history.get(name) or name in planned
             or not history))
    asked = {name for name in SAVED_ANSWER_STAGES.intersection(history)
             if can_be_filled(history[name][-1].gaps)}
    asked.update(name for name in stopped if history.get(name) and name != "ocr")
    return missing, frozenset(resolver.ordered(asked)) - missing


async def _expect_room(s: AsyncSession, batch: ProcessingBatch, *, to: str) -> None:
    room = await batch_room(s, batch.id)
    if room <= 0:
        raise LimitReached(limit=batch.spending_limit_inr, room=room, to=to)


async def _locked(s: AsyncSession, batch_id: str) -> ProcessingBatch:
    batch = await BatchRepository(s).lock(batch_id)
    if batch is None:
        raise NoSuchBatch(batch_id)
    return batch


def _is_running(batch: ProcessingBatch) -> bool:
    """Raises if the Batch has finished, and so takes no Report."""
    if batch.status == BatchStatus.FINISHED:
        raise BatchRefused(_FINISHED)
    return batch.status == BatchStatus.RUNNING


def _expect(batch: ProcessingBatch, status: BatchStatus, what: str) -> None:
    if batch.status != status:
        raise BatchRefused(f"The Batch {_IS[BatchStatus(batch.status)]}. Only one that "
                           f"{_IS[status]} {what}.")
