"""The backfill files already-ingested Reports by the same path as new ones:
the issuer stage and the step that files the Report, queued for a worker.

The three corpus Reports are rebuilt from passages cut from their real text,
run through the stage chain up to provenance (as they were ingested before
the issuer stage existed), then backfilled. REMC's was uploaded under the
wrong issuer's key, `rites-2024-25`; the backfill must still file it under
REMC Limited."""

import uuid

import pytest
from sqlalchemy import select

from fdi.modules.companies import CompanyRegistry
from fdi.modules.companies.services.resolution import (
    BEING_PROCESSED,
    ISSUER_QUEUED,
    backfill_companies,
)
from fdi.modules.documents.models import ProcessingRun, StageRun
from tests.integration.conftest import acme_report, fresh_cin, ingest
from tests.integration.step_worker import StepWorker

pytestmark = pytest.mark.integration

TCS_CIN = "L22210MH1995PLC084781"
RIL_CIN = "L17110MH1973PLC019786"
REMC_CIN = "U93000DL2013GOI256661"

TCS = [
    "Tata Consultancy Services Limited delivered growth.",
    "We have examined the relevant registers, records, forms, returns and disclosures "
    "received from the Directors of Tata Consultancy Services Limited having CIN "
    f"{TCS_CIN} and having registered office at 9th Floor, Nirmal Building, Mumbai",
    "Consolidated Balance Sheet as at March 31, 2026, for the year ended March 31, 2026",
]
RIL = [
    "Reliance Industries Limited had a record year. Reliance Industries Limited grew.",
    "I have examined the relevant registers, records, forms, returns and disclosures "
    f"received from the Directors of Reliance Industries Limited having CIN {RIL_CIN} "
    "and registered office at 3rd Floor, Maker Chambers IV, Nariman Point, Mumbai",
    "To, The Members, Reliance Retail Ventures Limited CIN: U51909MH2006PLC166166 "
    "4th Floor, Court House, Lokmanya Tilak Marg, Mumbai",
    "To, The Members, Reliance Retail Ventures Limited CIN: U51909MH2006PLC166166 "
    "4th Floor, Court House, Lokmanya Tilak Marg, Mumbai",
    "Year ended 31st March, 2026 Year ended 31st March, 2025",
    "Year ended 31st March, 2026 Year ended 31st March, 2025",
]
# RIL holds both statement sets; the others' fixtures hold one or none.
RIL_STATEMENTS = {
    5: "Standalone Statement of Profit and Loss for the year ended 31st March, 2026",
    6: "Consolidated Statement of Profit and Loss for the year ended 31st March, 2026",
}
REMC = [
    "REMC Limited (A Joint Venture of Indian Railways and RITES Limited)",
    "We have examined the compliance of conditions of Corporate Governance by REMC "
    f"LIMITED (CIN: {REMC_CIN}) for the period ended on 31st March, 2025",
]


@pytest.fixture
def backfill(session_factory, store):
    """`await backfill()`: run the command's service with a broker that takes nothing."""
    import fdi.workers.composition  # noqa: F401 -- registers every stage
    from fdi.modules.documents import REGISTRY, DagResolver, DispatchLimits, StepDispatcher

    class NoBroker:
        def apply_async(self, *_: object, **__: object) -> None:
            raise ConnectionRefusedError("no broker")

    dispatcher = StepDispatcher(session_factory, NoBroker(), DispatchLimits(),
                                DagResolver(REGISTRY.all()),
                                database_url=session_factory.kw["bind"].url.render_as_string(
                                    hide_password=False))

    async def run():
        links = await backfill_companies(
            session_factory=session_factory, store=store, dispatcher=dispatcher)
        return {link.doc_id: link for link in links}

    return run


async def steps_queued(session_factory, doc_id: str) -> list[str]:
    async with session_factory() as s:
        return list(await s.scalars(
            select(StageRun.stage_name)
            .where(StageRun.doc_id == doc_id, StageRun.status == "queued")))


async def work_off_the_backfill(session_factory, store, doc_id: str) -> None:
    """What a worker does with the queued `issuer` step and the one it makes due."""
    worker = StepWorker(session_factory, store, doc_id)
    for stage in ("issuer", "company_link"):
        assert await steps_queued(session_factory, doc_id) == [stage]
        assert (await worker.deliver(stage)).status == "done"


async def test_backfill_files_every_corpus_report_under_its_company(
    session_factory, store, backfill
) -> None:
    suffix = uuid.uuid4().hex[:8]
    docs = {}
    for doc_key, lines, headings in (
        (f"tcs-2025-26-{suffix}", TCS, None),
        (f"ril-2025-26-{suffix}", RIL, RIL_STATEMENTS),
        (f"rites-2024-25-{suffix}", REMC, None),
    ):
        # Ingested before the issuer stage existed: the chain stops at basis.
        docs[doc_key] = await ingest(
            session_factory, store, doc_key=doc_key, lines=lines, through="basis",
            headings=headings,
        )

    queued = await backfill()
    for doc_id in docs.values():
        assert (queued[doc_id].reason, queued[doc_id].company_id) == (ISSUER_QUEUED, None)
        await work_off_the_backfill(session_factory, store, doc_id)
        # What follows the issuer stage can call Azure, which a backfill must not do.
        assert await steps_queued(session_factory, doc_id) == []
        async with session_factory() as s:
            run = await s.scalar(
                select(ProcessingRun).where(ProcessingRun.doc_id == doc_id))
        assert run is not None and (run.plan, run.outcome) == (
            ["issuer", "company_link"], "complete")

    filed = await backfill()  # filed already: this says where
    async with session_factory() as s:
        registry = CompanyRegistry(s, store)
        by_doc = {}
        covers = {}
        for doc_key, doc_id in docs.items():
            company = await registry.get_company(filed[doc_id].company_id)
            assert company is not None, f"{doc_key} was not filed: {filed[doc_id].reason}"
            short = doc_key.rsplit("-", 1)[0]
            by_doc[short] = (company.cin, company.name)
            (report,) = [
                r for r in await registry.company_reports(company.id) if r.doc_id == doc_id
            ]
            covers[short] = (report.fiscal_year, report.bases_present)
        remc_id = filed[docs[f"rites-2024-25-{suffix}"]].company_id
        remc_reports = await registry.company_reports(remc_id)

    assert by_doc == {
        "tcs-2025-26": (TCS_CIN, "Tata Consultancy Services Limited"),
        "ril-2025-26": (RIL_CIN, "Reliance Industries Limited"),
        "rites-2024-25": (REMC_CIN, "REMC Limited"),
    }
    assert covers == {
        "tcs-2025-26": ("FY2025-26", ()),
        "ril-2025-26": ("FY2025-26", ("standalone", "consolidated")),
        "rites-2024-25": ("FY2024-25", ()),
    }
    assert f"rites-2024-25-{suffix}" in [r.doc_key for r in remc_reports]


async def test_backfill_skips_a_report_with_no_text_yet(
    session_factory, store, backfill
) -> None:
    doc_id = await ingest(
        session_factory, store, doc_key=f"early-{uuid.uuid4()}", lines=["x"], through="ocr"
    )

    assert doc_id not in await backfill()


async def test_backfill_skips_a_report_whose_text_is_out_of_date(
    session_factory, store, backfill
) -> None:
    from fdi.modules.documents import RegistryRepository

    doc_id = await ingest(session_factory, store, doc_key=f"outdated-{uuid.uuid4()}",
                          lines=acme_report(fresh_cin()), through="basis")
    run_id = str(uuid.uuid4())
    async with session_factory() as s:  # its text was read again, and nothing after it
        repo = RegistryRepository(s)
        ast = await repo.latest_completed_run(doc_id, "ast")
        await repo.start_run(run_id, doc_id, "ast", ast.stage_version, ast.input_hash, None)
        await repo.finish_run(run_id, "another", ast.artifact_key)
        await s.commit()
    link = (await backfill())[doc_id]
    assert (link.company_id, link.reason) == (
        None, "skipped: provenance must be made again first")
    assert await steps_queued(session_factory, doc_id) == []


async def test_one_report_failing_does_not_stop_the_others(
    session_factory, store, backfill, monkeypatch
) -> None:
    from fdi.modules.companies.services import resolution

    cin = fresh_cin()
    broken, healthy = [
        await ingest(session_factory, store, doc_key=f"{name}-{uuid.uuid4()}",
                     lines=acme_report(c), through="issuer")
        for name, c in (("broken", fresh_cin()), ("healthy", cin))]
    resolve = resolution.resolve_and_commit

    async def fail_on_one(*, doc_id: str, **kwargs):
        if doc_id == broken:
            raise OSError("its issuer result cannot be read")
        return await resolve(doc_id=doc_id, **kwargs)

    monkeypatch.setattr(resolution, "resolve_and_commit", fail_on_one)
    links = await backfill()
    assert links[healthy].cin == cin
    assert links[broken].company_id is None
    assert "failed" in links[broken].reason


async def test_a_current_report_is_filed_although_it_is_being_processed(
    session_factory, store, backfill
) -> None:
    doc_id = await ingest(
        session_factory, store, doc_key=f"busy-{uuid.uuid4()}", lines=acme_report(fresh_cin()))
    worker = StepWorker(session_factory, store, doc_id)
    await worker.request("company_link")
    assert (await backfill())[doc_id].company_id is not None
    assert await worker.queued() == ["company_link"], "its run goes on"
    assert (await worker.deliver("company_link")).status == "done"


async def test_backfill_queues_the_issuer_stage_once(session_factory, store, backfill) -> None:
    """Nothing more while it is queued, nor once its result is current."""
    doc_id = await ingest(
        session_factory, store, doc_key=f"current-{uuid.uuid4()}",
        lines=acme_report(fresh_cin()), through="provenance",
    )
    for reason in (ISSUER_QUEUED, BEING_PROCESSED):
        assert (await backfill())[doc_id].reason == reason
        assert await steps_queued(session_factory, doc_id) == ["issuer"]
    await work_off_the_backfill(session_factory, store, doc_id)
    for _ in range(2):
        assert (await backfill())[doc_id].company_id is not None

    async with session_factory() as s:
        runs = (await s.execute(select(StageRun.id).where(
            StageRun.doc_id == doc_id, StageRun.stage_name == "issuer"))).scalars().all()
    assert len(runs) == 1
