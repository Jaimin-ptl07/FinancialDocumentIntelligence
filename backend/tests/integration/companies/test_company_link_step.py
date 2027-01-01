"""The `company_link` step: filing a Report under its Company as a step of its own, so that
it can fail, be seen to fail, and be done again."""

import uuid
from collections.abc import AsyncIterator

import pytest
import sqlalchemy as sa

from fdi.modules.companies import CompanyRegistry
from fdi.modules.companies.services import resolution
from fdi.modules.documents import RegistryRepository
from fdi.modules.documents.models import Document, StageRun
from tests.integration.companies.test_report_link import hand_company, new_invitee
from tests.integration.conftest import acme_report, fresh_cin, ingest
from tests.integration.step_worker import StepWorker

pytestmark = pytest.mark.integration


@pytest.fixture
def cin() -> str:
    return fresh_cin()


@pytest.fixture
async def worker(session_factory, store, cin: str) -> AsyncIterator[StepWorker]:
    """A Report read up to its issuer, and filed nowhere. It has no reasoning, so there
    are no facts to store for it."""
    doc_id = await ingest(
        session_factory, store, doc_key=f"acme-{uuid.uuid4()}", lines=acme_report(cin))
    worker = StepWorker(session_factory, store, doc_id)
    yield worker
    await worker.close_what_is_open()


async def view(worker: StepWorker):  # type: ignore[no-untyped-def]
    async with worker.sf() as s:
        report = await CompanyRegistry(s, worker.store).report(worker.doc_id)
    assert report is not None
    return report


async def test_the_report_is_filed_under_its_company(worker: StepWorker, cin: str) -> None:
    await worker.request("company_link")
    step = await worker.deliver("company_link")
    report = await view(worker)
    assert report.company_id is not None
    async with worker.sf() as s:
        company = await CompanyRegistry(s, worker.store).get_company(report.company_id)
    assert company is not None and company.cin == cin
    assert (step.status, step.gaps) == ("done", None)
    receipt = await worker.store.get_json(step.artifact_key)
    assert set(receipt) == {"schema_version", "company_id", "link_status", "reason"}
    assert (receipt["schema_version"], receipt["company_id"], receipt["link_status"]) == (
        1, report.company_id, "linked")
    run = await worker.run()
    assert (run.plan, run.outcome) == (["company_link"], "complete")


async def test_filing_follows_the_issuer_and_brings_nothing_paid(worker: StepWorker) -> None:
    await worker.request("issuer", only={"issuer", "company_link"})
    assert await worker.queued() == ["issuer"]
    await worker.deliver("issuer")
    assert await worker.queued() == ["company_link"]
    await worker.deliver("company_link")
    assert await worker.queued() == []
    assert (await view(worker)).company_id is not None
    assert (await worker.run()).outcome == "complete"
    assert worker.paid.calls == 0


async def test_a_report_that_could_not_be_filed_is_a_failed_step(
    worker: StepWorker, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fail(*_: object, **__: object) -> None:
        raise OSError("the registry is away")

    await worker.request("company_link")
    with monkeypatch.context() as m:
        m.setattr(resolution.CompanyRegistry, "resolve_report", fail)
        step = await worker.deliver("company_link")
    assert step.status == "failed" and "the registry is away" in step.error
    assert await worker.queued() == ["company_link"], "tried again later"
    assert (await view(worker)).company_id is None

    await worker.request("company_link")
    assert (await worker.deliver("company_link")).status == "done"
    assert (await view(worker)).company_id is not None


async def test_an_issuer_result_that_has_gone_is_made_again(worker: StepWorker) -> None:
    async with worker.sf() as s:
        issuer = await RegistryRepository(s).latest_completed_run(worker.doc_id, "issuer")
        assert issuer is not None
        await s.execute(sa.update(StageRun).where(StageRun.id == issuer.id)
                        .values(artifact_key=f"test/{uuid.uuid4()}/gone.json"))
        await s.commit()
    await worker.request("company_link")
    assert (await worker.deliver("company_link")).error_kind == "missing_input"
    assert await worker.queued() == ["issuer"]
    await worker.deliver("issuer")
    assert (await worker.deliver("company_link")).status == "done"
    assert (await view(worker)).company_id is not None
    assert (await worker.run()).outcome == "complete" and worker.paid.calls == 0


async def test_filing_again_files_again_from_the_same_issuer(worker: StepWorker) -> None:
    """The stored receipt must not stand for the work: what it wrote is gone."""
    await worker.request("company_link")
    await worker.deliver("company_link")
    filed = (await view(worker)).company_id
    async with worker.sf() as s:
        await s.execute(sa.update(Document).where(Document.id == worker.doc_id)
                        .values(company_id=None, link_status=None, link_method=None))
        await s.commit()
    await worker.request("company_link")
    await worker.deliver("company_link")
    assert (await view(worker)).company_id == filed
    keys = {step.artifact_key for step in await worker.steps("company_link")}
    assert len(keys) == 2


async def test_what_an_invitee_corrected_stays(worker: StepWorker) -> None:
    await worker.request("company_link")
    await worker.deliver("company_link")
    invitee = await new_invitee(worker.sf)
    other = await hand_company(worker.sf, worker.store, invitee)
    async with worker.sf() as s:
        await CompanyRegistry(s, worker.store).link_report(
            worker.doc_id, company_id=other.id, invitee_id=invitee)
        await s.commit()
    await worker.request("company_link")
    await worker.deliver("company_link")
    report = await view(worker)
    assert (report.company_id, report.link_method) == (other.id, "confirmed_by_invitee")


async def test_a_worker_that_lost_the_step_files_nothing(
    worker: StepWorker, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It went silent before its transaction began, and the sweep gave the step away."""
    resolve = resolution.resolve_and_commit

    async def after_losing_it(**kwargs):  # type: ignore[no-untyped-def]
        async with worker.sf() as s:
            await s.execute(
                sa.update(StageRun)
                .where(StageRun.doc_id == worker.doc_id, StageRun.status == "running")
                .values(lease_token=str(uuid.uuid4())))
            await s.commit()
        return await resolve(**kwargs)

    monkeypatch.setattr(resolution, "resolve_and_commit", after_losing_it)
    await worker.request("company_link")
    assert (await worker.deliver("company_link")).status == "running", "not this worker's"
    assert (await view(worker)).company_id is None
