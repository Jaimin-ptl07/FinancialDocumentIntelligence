"""The `facts` step: a Report's Financial facts are stored by a step of its own, once its
figures are reasoned over and it is filed. It fails visibly, it follows every correction
of an Invitee, and asking for it never starts anything that is paid for."""

import asyncio
import threading
import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import contextmanager
from datetime import date

import pytest
import sqlalchemy as sa

from fdi.modules.companies import CompanyRegistry, CompanyRepository
from fdi.modules.documents.models import Document, ProcessingRun, StageRun
from fdi.modules.facts import FinancialFactService, project_document, request_facts
from fdi.modules.facts import service as facts_service
from fdi.modules.facts.models import FinancialObservationRow, FinancialProjection
from fdi.modules.identity.models import AppUser
from tests.integration.companies.test_report_link import hand_company, new_invitee
from tests.integration.financial_fixtures import (
    SCHEMA,
    ReportSpec,
    Row,
    _artifacts,
    put_artifact,
    seed_company,
)
from tests.integration.step_worker import STANDARD_SCHEMA_PATH, StepWorker

pytestmark = pytest.mark.integration

SPEC = ReportSpec("acme-2026", "FY2025-26", date(2026, 3, 31), rows=[
    Row("Revenue from operations", "RFOGRS", "2,67,021", "2,55,000"),
    Row("Profit for the year", "PATR", "49,454", "48,797")])


class FiledReport(StepWorker):
    """A Report that was read, filed and never projected, before any of it was a
    Processing run: `SPEC`, of a Company of its own."""

    company_id: str

    async def store_facts(self) -> StageRun:
        await self.request("facts")
        return await self.deliver("facts")

    async def correct_company(self, company_id: str, invitee_id: str) -> None:
        """What `PUT /reports/{id}/company` does."""
        async with self.sf() as s:
            await CompanyRegistry(s, self.store).link_report(
                self.doc_id, company_id=company_id, invitee_id=invitee_id)
            await request_facts(s, self.resolver, doc_id=self.doc_id, requested_by=invitee_id)
            await s.commit()

    async def companies_of_its_figures(self) -> set[str]:
        async with self.sf() as s:
            return set(await s.scalars(
                sa.select(FinancialObservationRow.company_id)
                .where(FinancialObservationRow.doc_id == self.doc_id)))

    async def set_document(self, **values: object) -> None:
        async with self.sf() as s:
            await s.execute(
                sa.update(Document).where(Document.id == self.doc_id).values(**values))
            await s.commit()

    async def add_result(self, stage: str, body: dict[str, object]) -> None:
        async with self.sf() as s:
            await put_artifact(s, self.store, self.doc_id, stage, body)
            await s.commit()


@pytest.fixture
async def report(session_factory, store) -> AsyncIterator[FiledReport]:
    async with session_factory() as s:
        await FinancialFactService(session=s, store=store).seed_concepts(SCHEMA)
        await s.commit()
        seeded = await seed_company(s, store, {"2026": SPEC})
    report = FiledReport(session_factory, store, seeded.docs["2026"])
    report.company_id = seeded.company_id
    yield report
    await report.close_what_is_open()


@pytest.fixture
async def invitee_id(session_factory) -> str:
    return await new_invitee(session_factory)


@contextmanager
def held_while_projecting(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[tuple[threading.Event, Callable[[], None]]]:
    """Stop the first projection after it has read the Report, and before it writes."""
    reached, go_on = threading.Event(), threading.Event()
    project = facts_service.project_report

    def held(*args, **kwargs):  # type: ignore[no-untyped-def]
        if not reached.is_set():
            reached.set()
            assert go_on.wait(60)
        return project(*args, **kwargs)

    monkeypatch.setattr(facts_service, "project_report", held)
    try:
        yield reached, go_on.set
    finally:
        go_on.set()


# --- stored after both inputs ------------------------------------------------------


async def test_facts_are_stored_after_both_inputs(report: FiledReport) -> None:
    async with report.sf() as s:
        company = await CompanyRepository(s).get(report.company_id)
        assert company is not None
        issuer = {"cin": company.cin, "issuer_name": company.name, "reason": "printed",
                  "fiscal_year": "FY2025-26", "period_start": "2025-04-01",
                  "period_end": "2026-03-31"}
    await report.add_result("issuer", issuer)
    await report.request("fog_reason")
    await report.request("company_link")
    assert await report.queued() == ["fog_reason", "company_link"]

    await report.deliver("company_link")
    assert await report.queued() == ["fog_reason"], "the facts wait for the other input"
    await report.finish("fog_reason", dict(_artifacts(report.doc_id, SPEC)["fog_reason"]))
    assert await report.queued() == ["facts"]

    step = await report.deliver("facts")
    assert (step.status, step.gaps) == ("done", None)
    receipt = await report.store.get_json(step.artifact_key)
    assert receipt == {"schema_version": 1, "status": "projected", "reason": "",
                       "observations": receipt["observations"]}
    assert receipt["observations"] > 0
    assert await report.companies_of_its_figures() == {report.company_id}
    run = await report.run()
    assert run.outcome == "complete"
    assert set(run.plan) == {"fog_reason", "company_link", "facts"}


async def test_a_run_of_the_release_before_still_gets_its_facts(report: FiledReport) -> None:
    """Its plan was stored before `facts` was a step, and it was open at the deploy."""
    await report.request("fog_reason")
    async with report.sf() as s:
        await s.execute(sa.update(ProcessingRun).where(ProcessingRun.doc_id == report.doc_id)
                        .values(plan=["fog_reason"]))
        await s.commit()
    await report.finish("fog_reason", dict(_artifacts(report.doc_id, SPEC)["fog_reason"]))
    assert await report.queued() == ["facts"]
    await report.deliver("facts")
    assert await report.companies_of_its_figures() == {report.company_id}
    run = await report.run()
    assert (run.plan, run.outcome) == (["fog_reason", "facts"], "complete")


async def test_storing_the_same_facts_again_changes_nothing(report: FiledReport) -> None:
    await report.store_facts()
    step = await report.store_facts()
    assert (await report.store.get_json(step.artifact_key))["status"] == "unchanged"
    assert await report.companies_of_its_figures() == {report.company_id}


# --- failing visibly ------------------------------------------------------------------


async def test_a_failed_projection_is_a_failed_step(
    report: FiledReport, invitee_id: str
) -> None:
    """Not only a line in the log. The figures there are stay until it can be done."""
    await report.store_facts()
    async with report.sf() as s:
        await s.execute(
            sa.update(StageRun)
            .where(StageRun.doc_id == report.doc_id, StageRun.stage_name == "ocr")
            .values(artifact_key=f"test/{uuid.uuid4()}/gone.json"))
        await s.commit()
    other = await hand_company(report.sf, report.store, invitee_id)
    await report.correct_company(other.id, invitee_id)

    step = await report.deliver("facts")
    assert step.status == "failed"
    assert "ocr" in step.error
    assert step.error_kind == "missing_input"
    run = await report.run()
    assert (run.outcome, run.gaps) == (
        "with_gaps", {"facts": {"stopped": "missing_input"}}), "the PDF is not read again"
    assert await report.queued() == [] and report.paid.calls == 0
    assert await report.companies_of_its_figures() == {report.company_id}


@pytest.mark.parametrize("schema", [None, {}])  # {}: what a corrupt file is read as
async def test_facts_are_not_stored_without_the_taxonomy(
    report: FiledReport, schema: object
) -> None:
    report.services["schema"] = schema
    step = await report.store_facts()
    assert step.status == "failed" and "taxonomy" in step.error
    assert step.error_kind == "unavailable" and await report.queued() == ["facts"]
    assert await report.companies_of_its_figures() == set()


async def test_a_worker_that_lost_the_step_stores_nothing(
    report: FiledReport, monkeypatch: pytest.MonkeyPatch
) -> None:
    with held_while_projecting(monkeypatch) as (reached, go_on):
        await report.request("facts")
        late = asyncio.create_task(report.deliver("facts"))
        assert await asyncio.to_thread(reached.wait, 60)
        async with report.sf() as s:
            await s.execute(
                sa.update(StageRun)
                .where(StageRun.doc_id == report.doc_id, StageRun.stage_name == "facts")
                .values(lease_token=str(uuid.uuid4())))
            await s.commit()
        go_on()
        assert (await late).status == "running", "not this worker's any more"
    async with report.sf() as s:
        assert await s.get(FinancialProjection, report.doc_id) is None
    assert await report.companies_of_its_figures() == set()


# --- what an Invitee says -----------------------------------------------------------------


async def test_awaiting_confirmation_finishes_with_that_gap(report: FiledReport) -> None:
    await report.set_document(link_status="awaiting_confirmation", link_method="cin")
    step = await report.store_facts()
    assert (step.status, step.gaps) == ("done", {"awaiting_confirmation": True})
    run = await report.run()
    assert (run.outcome, run.gaps) == (
        "with_gaps", {"facts": {"awaiting_confirmation": True}})
    assert await report.companies_of_its_figures() == set()


async def test_confirming_the_company_requests_facts(
    report: FiledReport, make_client, invitee
) -> None:
    await report.set_document(link_status="awaiting_confirmation", link_method="cin")
    await report.store_facts()
    async with make_client(invitee) as client:
        confirmed = await client.put(f"/api/v1/reports/{report.doc_id}/company",
                                     json={"company_id": report.company_id})
    assert confirmed.status_code == 200, confirmed.text
    assert await report.queued() == ["facts"]
    async with report.sf() as s:
        who = await s.scalar(sa.select(AppUser.id).where(AppUser.email == invitee[0]))
    assert (await report.run()).requested_by == who

    step = await report.deliver("facts")
    assert (step.status, step.gaps) == ("done", None)
    assert await report.companies_of_its_figures() == {report.company_id}
    assert (await report.run()).outcome == "complete"


async def test_a_correction_during_the_step_wins(
    report: FiledReport, invitee_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = await hand_company(report.sf, report.store, invitee_id)
    with held_while_projecting(monkeypatch) as (reached, go_on):
        await report.request("facts")
        running = asyncio.create_task(report.deliver("facts"))
        assert await asyncio.to_thread(reached.wait, 60)
        await asyncio.wait_for(report.correct_company(other.id, invitee_id), 10)
        go_on()
        assert (await running).status == "done"
    assert await report.companies_of_its_figures() == {other.id}, "never the Company it read"
    assert await report.queued() == ["facts"], "the correction asked for it too"
    await report.deliver("facts")
    assert await report.companies_of_its_figures() == {other.id}
    assert await report.queued() == []
    assert (await report.run()).outcome == "complete"


async def test_an_old_report_can_be_corrected_without_paid_steps(
    report: FiledReport, make_client, invitee
) -> None:
    """It has no Processing run, and its reasoning is out of date: to make that again is
    what nobody asked for."""
    await report.add_result("fog_mapping", dict(_artifacts(report.doc_id, SPEC)["fog_mapping"]))
    url = f"/api/v1/reports/{report.doc_id}"
    async with make_client(invitee) as client:
        before = (await client.get(url)).json()
        corrected = await client.put(f"{url}/fiscal-year", json={"fiscal_year": "FY2024-25"})
        assert corrected.status_code == 200, corrected.text
        assert await report.statuses() == [("facts", "queued")]
        await report.deliver("facts")
        after = (await client.get(url)).json()

    run = await report.run()
    assert (run.from_stage, run.plan, run.outcome) == ("facts", ["facts"], "complete")
    assert await report.statuses() == [("facts", "done")]
    assert report.paid.calls == 0
    async with report.sf() as s:
        years = set(await s.scalars(
            sa.select(FinancialObservationRow.report_fiscal_year)
            .where(FinancialObservationRow.doc_id == report.doc_id)))
    assert years == {"FY2024-25"}
    # Nothing more is missing of it than before.
    assert before["stages_total"] - before["stages_done"] == (
        after["stages_total"] - after["stages_done"])


async def test_a_report_without_figures_is_corrected_without_a_run(
    report: FiledReport, invitee_id: str
) -> None:
    """Its facts are stored under what the Invitee said once there is something to store."""
    async with report.sf() as s:
        await s.execute(sa.delete(StageRun).where(
            StageRun.doc_id == report.doc_id, StageRun.stage_name == "fog_reason"))
        await s.commit()
    other = await hand_company(report.sf, report.store, invitee_id)
    await report.correct_company(other.id, invitee_id)
    assert await report.statuses() == []


# --- many at once ---------------------------------------------------------------------------


async def test_corrections_and_projections_at_once_do_not_deadlock(
    session_factory, store, invitee_id: str
) -> None:
    """A projection locks Companies and then the Report; a correction the Report and then a
    Company. Two Reports move between two Companies while both are projected."""
    async with session_factory() as s:
        await FinancialFactService(session=s, store=store).seed_concepts(SCHEMA)
        await s.commit()
        seeded = await seed_company(s, store, {
            "a": SPEC, "b": ReportSpec("acme-2025", "FY2024-25", date(2025, 3, 31), rows=[
                Row("Revenue from operations", "RFOGRS", "2,55,324")])})
    other = await hand_company(session_factory, store, invitee_id)
    reports = []
    for doc_id in seeded.docs.values():
        report = FiledReport(session_factory, store, doc_id)
        report.company_id = seeded.company_id
        reports.append(report)

    async def project(report: FiledReport) -> None:
        await project_document(
            session_factory=session_factory, store=store, doc_id=report.doc_id,
            formulas_schema=SCHEMA, standard_schema_path=STANDARD_SCHEMA_PATH, force=True)

    target = other.id
    for target in (other.id, seeded.company_id) * 3:
        await asyncio.wait_for(asyncio.gather(
            *(project(r) for r in reports),
            *(r.correct_company(target, invitee_id) for r in reports),
            *(project(r) for r in reports)), timeout=60)
    for report in reports:
        await report.deliver("facts")
        assert await report.companies_of_its_figures() == {target}
    await reports[0].close_what_is_open()
