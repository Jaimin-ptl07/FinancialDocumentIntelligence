"""A corrected re-upload is a new version of the same Report (S2.6, #53); a
second Report for the same year waits for an Invitee (#183).

Each upload goes through intake and the real stage chain (fake OCR -> ... ->
issuer), then `CompanyRegistry.resolve_report`. Assertions are on what an
Invitee sees: the Company's history (`company_reports`), one entry per
Report, newest Fiscal year first."""

import asyncio
import uuid

import pytest

from fdi.modules.companies import CompanyRegistry
from fdi.modules.companies.services.registry import ReportExists
from fdi.modules.documents import DocumentRepository
from tests.integration.companies.test_report_link import new_invitee
from tests.integration.conftest import acme_report, fresh_cin, ingest

pytestmark = pytest.mark.integration


@pytest.fixture
async def invitee_id(session_factory) -> str:
    return await new_invitee(session_factory)


async def upload_and_file(session_factory, store, *, doc_key: str, lines: list[str]):
    doc_id = await ingest(session_factory, store, doc_key=doc_key, lines=lines)
    async with session_factory() as s:
        link = await CompanyRegistry(s, store).resolve_report(doc_id)
        await s.commit()
    assert link.company_id is not None
    return doc_id, link.company_id


async def history(session_factory, store, company_id: str):
    async with session_factory() as s:
        return await CompanyRegistry(s, store).company_reports(company_id)


def fy2025(cin: str) -> list[str]:
    return [*acme_report(cin), "for the year ended 31st March 2025"]


async def test_a_corrected_copy_under_the_same_doc_key_is_a_second_version_of_one_report(
    session_factory, store
) -> None:
    cin, doc_key = fresh_cin(), f"acme-{uuid.uuid4()}"
    first, company_id = await upload_and_file(
        session_factory, store, doc_key=doc_key, lines=fy2025(cin)
    )
    corrected, _ = await upload_and_file(
        session_factory, store, doc_key=doc_key, lines=fy2025(cin)
    )

    (report,) = await history(session_factory, store, company_id)

    assert first != corrected
    assert (report.doc_id, report.doc_key, report.version) == (corrected, doc_key, 2)
    assert report.fiscal_year == "FY2024-25"


async def test_a_second_report_for_the_year_waits_until_an_invitee_says_it_replaces_the_first(
    session_factory, store, invitee_id
) -> None:
    cin = fresh_cin()
    old_key, new_key = f"acme-fy25-{uuid.uuid4()}", f"acme-2024-25-{uuid.uuid4()}"
    older, company_id = await upload_and_file(
        session_factory, store, doc_key=old_key, lines=fy2025(cin)
    )
    newer, _ = await upload_and_file(session_factory, store, doc_key=new_key, lines=fy2025(cin))

    # Shown beside the first, which stays the one in use (#183).
    reports = await history(session_factory, store, company_id)
    assert [(r.doc_id, r.link_status) for r in reports] == [
        (newer, "awaiting_confirmation"), (older, "linked")]
    assert reports[0].existing_report is not None
    assert reports[0].existing_report.doc_id == older
    async with session_factory() as s:
        registry = CompanyRegistry(s, store)
        assert [d.id for d in await registry.report_documents(company_id)] == [older]
        (summary,) = await registry.summarise([await registry.get_company(company_id)])
        assert summary.report_count == 1  # the year counts once
        with pytest.raises(ReportExists):
            await registry.link_report(newer, company_id=company_id, invitee_id=invitee_id)
        await s.rollback()

    async with session_factory() as s:
        await CompanyRegistry(s, store).link_report(
            newer, company_id=company_id, invitee_id=invitee_id, replaces=older)
        await s.commit()
    reports = await history(session_factory, store, company_id)
    assert [(r.doc_id, r.doc_key, r.fiscal_year) for r in reports] == [
        (newer, new_key, "FY2024-25")
    ]

    # The older upload is not re-keyed: its doc_key still names its own Report.
    async with session_factory() as s:
        assert [d.id for d in await DocumentRepository(s).list_by_doc_key(old_key)] == [older]


async def test_of_two_reports_for_one_year_resolving_at_once_one_waits(
    session_factory, store
) -> None:
    cin = fresh_cin()
    # The Company exists already, so only its row lock holds the second back.
    _, company_id = await upload_and_file(
        session_factory, store, doc_key=f"acme-{uuid.uuid4()}",
        lines=[*acme_report(cin), "for the year ended 31st March 2020"],
    )
    a, b = [
        await ingest(session_factory, store, doc_key=f"race-{uuid.uuid4()}", lines=fy2025(cin))
        for _ in range(2)
    ]
    async with session_factory() as first, session_factory() as second:
        await CompanyRegistry(first, store).resolve_report(a)
        racing = asyncio.create_task(CompanyRegistry(second, store).resolve_report(b))
        await asyncio.sleep(1.0)
        assert not racing.done()
        await first.commit()
        link = await racing
        await second.commit()

    assert (link.link_status, link.company_id) == ("awaiting_confirmation", company_id)


async def test_reports_with_no_fiscal_year_are_never_merged(session_factory, store) -> None:
    cin = fresh_cin()
    a, company_id = await upload_and_file(
        session_factory, store, doc_key=f"acme-a-{uuid.uuid4()}", lines=acme_report(cin)
    )
    b, _ = await upload_and_file(
        session_factory, store, doc_key=f"acme-b-{uuid.uuid4()}", lines=acme_report(cin)
    )

    reports = await history(session_factory, store, company_id)

    assert {r.doc_id for r in reports} == {a, b}
    assert all(r.fiscal_year is None for r in reports)


async def test_different_fiscal_years_under_other_doc_keys_are_each_their_own_report(
    session_factory, store
) -> None:
    cin = fresh_cin()
    fy25, company_id = await upload_and_file(
        session_factory, store, doc_key=f"acme-{uuid.uuid4()}", lines=fy2025(cin)
    )
    fy26, _ = await upload_and_file(
        session_factory, store, doc_key=f"acme-{uuid.uuid4()}",
        lines=[*acme_report(cin), "for the year ended 31st March 2026"],
    )

    reports = await history(session_factory, store, company_id)

    assert [(r.doc_id, r.fiscal_year) for r in reports] == [
        (fy26, "FY2025-26"), (fy25, "FY2024-25"),
    ]


async def test_a_corrected_version_that_changes_the_fiscal_year_still_shows_once(
    session_factory, store
) -> None:
    cin, doc_key = fresh_cin(), f"acme-{uuid.uuid4()}"
    await upload_and_file(session_factory, store, doc_key=doc_key, lines=fy2025(cin))
    corrected, company_id = await upload_and_file(
        session_factory, store, doc_key=doc_key,
        lines=[*acme_report(cin), "for the year ended 31st March 2026"],
    )

    reports = await history(session_factory, store, company_id)

    assert [(r.doc_id, r.version, r.fiscal_year) for r in reports] == [
        (corrected, 2, "FY2025-26")
    ]
