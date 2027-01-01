"""A person's Retry (E2 spec §5.2): what failed or is missing in a Report is asked for
again, from what is saved, with all its attempts anew."""

from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from fdi.modules.documents.pipeline.resolver import DagResolver
from fdi.modules.documents.repositories.registry import RegistryRepository
from fdi.modules.documents.schemas import ProcessingOut
from fdi.modules.documents.services.outside import Outside
from fdi.modules.documents.services.processing import (
    HeldByBatch,
    ReportBusy,
    ReportGone,
    request_processing,
)
from fdi.modules.documents.services.report_facts import steps_to_retry
from fdi.modules.documents.services.report_statuses import ReportStatuses
from fdi.modules.documents.services.retry_cost import RetryCost

# Costs are shown with two decimals.
_ROUNDING = 0.01


class NothingToRetry(ValueError):
    """Nothing in the Report failed or is missing that another attempt could give."""

    def __init__(self, doc_id: str) -> None:
        super().__init__(f"nothing in document {doc_id} needs to be retried")


class CostNotAccepted(ValueError):
    """It costs more than the person agreed to. `processing` shows what it costs now."""

    def __init__(self, processing: ProcessingOut) -> None:
        super().__init__("the cost of the Retry was not accepted")
        self.processing = processing


@dataclass(frozen=True)
class AcceptedCost:
    """What a person has seen and agreed to. `unknown`: also a cost that nobody can name."""

    inr: float = 0.0
    unknown: bool = False

    def covers(self, cost: RetryCost) -> bool:
        if cost.inr is None:
            return self.unknown
        return cost.inr <= self.inr + _ROUNDING


@dataclass(frozen=True)
class Retry:
    """`steps`: those this press asked for. None when an open Retry has them all already.
    `outside`: for the Report's status while it is still locked. What that needs from files
    was read before the lock."""

    run_id: str
    created: bool
    steps: tuple[str, ...]
    cost: RetryCost
    outside: Outside


async def retry_processing(
    s: AsyncSession, resolver: DagResolver, statuses: ReportStatuses, *, doc_id: str,
    user_id: str, accepted: AcceptedCost, correlation_id: str = "",
    batch_id: str | None = None, outside: Outside | None = None,
) -> Retry:
    """Ask for every step that stopped, has gaps or is owed (`steps_to_retry`), in one
    Processing run, a Retry of the last one. The caller commits.

    Pressed twice, both belong to the one Retry. So does a step that stopped while it was
    open. A Retry asks for every gap there is, so an ordinary request that joins it makes
    nothing be paid for that the person was not told.

    The cost is worked out here again, under the Report's lock, and has to be `accepted`.
    Files, prompts and models are read before the lock, which a worker may wait for. If the
    Report changed in between so that they do not fit, nothing is asked for.
    A prompt or model that an admin publishes between this and the start of a step can
    still change it.

    A Report from before Processing runs has none to retry: an ordinary run is opened, and
    no result of that time can have its gaps filled.

    With `batch_id` the run is that Batch's, which pays for it (`retry_report` in
    `services/batches.py`). One asked for there and one asked for on the Report's page do not
    join each other.

    `outside`: one for all, if several Reports are retried after each other.

    Raises `ReportGone`, `HeldByBatch` while a run is open that waits in its Batch or belongs
    to one that is not asking, `ReportBusy` while another is, `NothingToRetry` and
    `CostNotAccepted`."""
    outside = outside or statuses.outside()
    outside.reopen()
    await statuses.facts(s, [doc_id], outside, for_batch=batch_id)
    outside.close()
    await RegistryRepository(s).lock_document(doc_id)
    facts = (await statuses.facts(s, [doc_id], outside, for_batch=batch_id)).get(doc_id)
    if facts is None:
        raise ReportGone(doc_id)
    run, free = facts.open_run, RetryCost(0.0, None)
    if run is not None and not facts.joins_open_run:
        if run.batch is not None and (run.batch.id != batch_id or run.batch.held):
            raise HeldByBatch(run.batch.name, run.batch.status)
        raise ReportBusy(doc_id)
    steps = steps_to_retry(facts)
    if not steps:
        if run is not None:
            return Retry(run.id, False, (), free, outside)
        raise NothingToRetry(doc_id)
    cost = facts.retry_cost or free
    if (cost.paid and outside.missed) or not accepted.covers(cost):
        raise CostNotAccepted(await statuses.said(s, facts))
    last = facts.last_run
    asked = [
        await request_processing(
            s, resolver, doc_id=doc_id, from_stage=step, requested_by=user_id,
            correlation_id=correlation_id, retry_of=last.id if last is not None else None,
            batch_id=batch_id)
        for step in steps]
    return Retry(asked[0].run_id, asked[0].created, steps, cost, outside)
