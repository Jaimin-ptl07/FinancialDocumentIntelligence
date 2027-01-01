"""A Report is deleted while its steps go on (#218). Every write about its steps happens
under the Report's lock, and so does the deletion of its rows: a step that ends at the
same time is either deleted with what it queued, or finds nothing to end.

Without the lock the deletion waits for the row of the step that is ending, and does not
see the attempt queued beside it, which then keeps the Report from being deleted."""

import asyncio

import pytest
import sqlalchemy
from sqlalchemy import func, select

from fdi.modules.companies import ReportEraseHook, ReportEraseHooks
from fdi.modules.companies.services.filings import erase_report
from fdi.modules.documents import DocumentRepository, RegistryRepository, request_processing
from fdi.modules.documents.models import Document, ProcessingRun, StageRun
from fdi.modules.documents.repositories.steps import StepRepository
from fdi.modules.documents.services.dispatching import postpone_step
from fdi.modules.documents.services.processing import ReportGone, settle_run
from tests.integration.documents.test_leased_steps import Report

pytestmark = pytest.mark.integration


@pytest.fixture
async def report(session_factory, store, postgres_url) -> Report:
    return await Report(session_factory, store, postgres_url).create()


async def erase(report: Report) -> None:
    """As both routes do."""
    hooks = ReportEraseHooks()
    hooks.register(ReportEraseHook(name="nothing"))
    async with report.sf() as s:
        doc = await DocumentRepository(s).get(report.id)
        assert doc is not None
        await erase_report(s, doc=doc, store=report.store, services={}, hooks=hooks)
        await s.commit()


async def somebody_waits_for_a_lock(report: Report) -> None:
    async with asyncio.timeout(30):
        while True:
            async with report.sf() as s:
                if await s.scalar(sqlalchemy.text(
                        "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock' "
                        "AND datname = current_database()")):
                    return
            await asyncio.sleep(0.05)


async def assert_gone(report: Report, run_id: str) -> None:
    """No row is left but the Processing run, which the deletion closed. The repair check
    finds nothing to do."""
    assert await report.steps() == []
    assert await report.charges() == 0
    async with report.sf() as s:
        assert await s.scalar(
            select(func.count()).select_from(Document).where(Document.id == report.id)) == 0
        run = await s.get(ProcessingRun, run_id)
        assert run is not None
        assert (run.doc_id, run.outcome) == (None, "cancelled")
        assert run.finished_at is not None
    async with report.sf() as s:
        assert await settle_run(s, report.resolver, run_id) == ()
        await s.commit()
    assert await report.steps() == []


async def test_the_deletion_waits_for_a_step_that_is_ending(report: Report) -> None:
    await report.request("a")
    [step] = await report.steps("a")
    run_id = (await report.run()).id
    async with report.sf() as ending:
        await RegistryRepository(ending).lock_document(report.id)
        await ending.execute(sqlalchemy.update(StageRun).where(StageRun.id == step.id)
                             .values(status="failed", error_kind="unavailable"))
        deletion = asyncio.create_task(erase(report))
        await somebody_waits_for_a_lock(report)
        await StepRepository(ending).queue_step(
            run_id=run_id, doc_id=report.id, stage="a", attempt=2)
        await ending.commit()
    await asyncio.wait_for(deletion, 30)
    await assert_gone(report, run_id)


@pytest.mark.parametrize("fails", [True, False])
async def test_a_step_that_ends_after_the_deletion_ends_quietly(
    report: Report, fails: bool
) -> None:
    await report.request("a")
    run_id = (await report.run()).id

    async def deleted_meanwhile() -> None:
        await erase(report)
        if fails:
            raise ConnectionRefusedError("and it fails too")

    report.stages["a"].during = deleted_meanwhile
    assert await report.deliver("a") == ()
    assert report.stages["a"].calls == 1
    await assert_gone(report, run_id)


async def test_what_waited_for_the_deletion_finds_nothing_to_do(report: Report) -> None:
    await report.request("a")
    [step] = await report.steps("a")
    run_id = (await report.run()).id
    async with report.sf() as asking:
        # It has read the Report, as a route has, before the deletion.
        seen = await RegistryRepository(asking).get_document(report.id)
        assert seen is not None
        async with report.sf() as deleting:
            await DocumentRepository(deleting).delete(report.id)

            async def ask() -> None:
                try:
                    await request_processing(
                        asking, report.resolver, doc_id=report.id, from_stage="a")
                finally:
                    await asking.rollback()  # as its route does, which gives the lock back

            async def postpone() -> bool:
                async with report.sf() as s:
                    return await postpone_step(s, step.id, "no MinIO")

            waiting = [asyncio.create_task(w) for w in (
                ask(), postpone(), report.deliver("a"))]
            await somebody_waits_for_a_lock(report)
            await asyncio.sleep(1)  # the other two get there as well
            assert not any(w.done() for w in waiting)
            await deleting.commit()
        asked, postponed, delivered = await asyncio.wait_for(
            asyncio.gather(*waiting, return_exceptions=True), 30)
    assert isinstance(asked, ReportGone)
    assert postponed is False
    assert delivered == ()
    assert report.stages["a"].calls == 0
    await assert_gone(report, run_id)
