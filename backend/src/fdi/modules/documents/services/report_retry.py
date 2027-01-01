"""A person's Retry (E2 spec §5.2): what failed or is missing in a Report is asked for
again, from what is saved, with all its attempts anew."""

from sqlalchemy.ext.asyncio import AsyncSession

from fdi.modules.documents.pipeline.resolver import DagResolver
from fdi.modules.documents.repositories.registry import RegistryRepository
from fdi.modules.documents.repositories.status import StatusRepository
from fdi.modules.documents.services.processing import (
    ReportBusy,
    ReportGone,
    RequestedRun,
    request_processing,
)
from fdi.modules.documents.services.report_facts import status_facts, steps_to_retry


class NothingToRetry(ValueError):
    """Nothing in the Report failed or is missing that another attempt could give."""

    def __init__(self, doc_id: str) -> None:
        super().__init__(f"nothing in document {doc_id} needs to be retried")


async def retry_processing(
    s: AsyncSession, resolver: DagResolver, *, doc_id: str, user_id: str,
    correlation_id: str = "",
) -> RequestedRun:
    """Ask for every step that stopped, has gaps or is owed (`steps_to_retry`), in one
    Processing run, a Retry of the last one. The caller commits.

    Pressed twice, both belong to the one Retry. So does a step that stopped while it was
    open. A Retry asks for every gap there is, so an ordinary request that joins it makes
    nothing be paid for that the person was not told.

    A Report from before Processing runs has none to retry: an ordinary run is opened, and
    no result of that time can have its gaps filled.

    Raises `ReportGone`, `ReportBusy` while a run that is no Retry is open, and
    `NothingToRetry`."""
    await RegistryRepository(s).lock_document(doc_id)
    report = (await StatusRepository(s).reports([doc_id])).get(doc_id)
    if report is None:
        raise ReportGone(doc_id)
    facts = status_facts(report, resolver, outages={})
    run = facts.open_run
    if run is not None and run.retry_of is None:
        raise ReportBusy(doc_id)
    steps = steps_to_retry(facts)
    if not steps:
        if run is not None:
            return RequestedRun(run.id, False, ())
        raise NothingToRetry(doc_id)
    last = facts.last_run
    asked = [
        await request_processing(
            s, resolver, doc_id=doc_id, from_stage=step, requested_by=user_id,
            correlation_id=correlation_id, retry_of=last.id if last is not None else None)
        for step in steps]
    return RequestedRun(asked[0].run_id, asked[0].created,
                        tuple(step_id for request in asked for step_id in request.step_ids))
