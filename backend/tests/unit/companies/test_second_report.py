"""A second Report for a Company and Fiscal year that already have one never
takes its place unasked (#183, ADR-0020).

The real `CompanyRegistry` and `CompanyRepository` over in-memory SQLite; only
the stage artifacts are faked. The first test is the defect as #183 reports
it: the second Report used to be filed at once, and to stand for the year."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from fdi.modules.companies.models import Company
from fdi.modules.companies.presenters import refused
from fdi.modules.companies.repositories.companies import CompanyRepository
from fdi.modules.companies.services import filings
from fdi.modules.companies.services import registry as registry_module
from fdi.modules.companies.services.filings import upload_into_company
from fdi.modules.companies.services.registry import CompanyRegistry, ReportExists
from fdi.modules.documents import DocumentRepository
from fdi.modules.documents.models import Document
from fdi.modules.identity.models import AppUser
from tests.unit.companies.sqlite_session import AsyncOverSync, sqlite_session

ACME, OTHER = "L17110MH1973PLC019786", "L22210MH1995PLC084781"
T0 = datetime(2026, 12, 1, tzinfo=UTC)
FY24, FY25 = "FY2024-25", "FY2025-26"
PERIODS = {FY24: ("2024-04-01", "2025-03-31"), FY25: ("2025-04-01", "2026-03-31")}


class World:
    """Reports as uploaded, and what the issuer stage reads on each."""

    def __init__(self, session: AsyncOverSync) -> None:
        self.s = session
        self.issuer: dict[str, dict[str, object]] = {}
        self.uploads = 0
        self.audited: list[tuple[object, object]] = []
        session.add(AppUser(id="ana", email="ana@example.test", password_hash="x"))
        session.add(Company(id="acme", cin=ACME, name="Acme Limited"))
        session.add(Company(id="other", cin=OTHER, name="Other Limited"))
        session.sync.flush()

    @property
    def registry(self) -> CompanyRegistry:
        return CompanyRegistry(self.s, None)  # type: ignore[arg-type]

    @property
    def repo(self) -> CompanyRepository:
        return CompanyRepository(self.s)  # type: ignore[arg-type]

    def uploaded(self, doc_id: str, *, key: str | None = None, version: int = 1,
                 **columns: object) -> None:
        self.uploads += 1
        self.s.add(Document(id=doc_id, checksum=doc_id, filename=f"{doc_id}.pdf",
                            doc_key=key or doc_id, version=version,
                            created_at=T0 + timedelta(hours=self.uploads), **columns))
        self.s.sync.flush()

    def reads(self, doc_id: str, fy: str | None, cin: str | None = ACME) -> None:
        start, end = PERIODS[fy] if fy else (None, None)
        self.issuer[doc_id] = {
            "cin": cin, "issuer_name": "Printed Limited" if cin else None, "reason": "printed",
            "fiscal_year": fy, "period_start": start, "period_end": end,
            "cin_candidates": [], "name_candidates": [],
        }

    async def file(self, doc_id: str, fy: str | None = FY24, *, cin: str | None = ACME,
                   key: str | None = None, version: int = 1) -> Any:
        """Upload it, read it, resolve it: what the worker does."""
        self.uploaded(doc_id, key=key, version=version)
        self.reads(doc_id, fy, cin)
        return await self.registry.resolve_report(doc_id)

    async def used(self, company: str = "acme") -> list[str]:
        """What a question about the Company is answered from."""
        return [d.id for d in await self.registry.report_documents(company)]

    async def shown(self, company: str = "acme") -> list[tuple[str, str | None]]:
        return [(r.doc_id, r.link_status) for r in await self.registry.company_reports(company)]


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    with sqlite_session() as session:
        w = World(session)

        async def read_artifact(repo: object, store: object, doc_id: str, stage: str) -> object:
            return w.issuer.get(doc_id) if stage == "issuer" else None

        async def read_artifacts(
            repo: object, store: object, doc_ids: list[str], stages: object
        ) -> dict[tuple[str, str], object]:
            return {(d, "issuer"): w.issuer[d] for d in doc_ids if d in w.issuer}

        class Runs:
            def __init__(self, session: object) -> None: ...

            async def latest_statuses(self, doc_ids: list[str]) -> tuple[object, object]:
                return {}, set()

            async def processing_plans(self, doc_ids: list[str]) -> dict[str, object]:
                return {}

            async def page_counts(self, doc_ids: list[str]) -> dict[str, int]:
                return {}

        async def by_cin(self: CompanyRepository, *, cin: str, name: str) -> tuple[Company, bool]:
            found = await self.get_by_cin(cin)
            assert found is not None  # ON CONFLICT is PostgreSQL's: seeded here
            return found, False

        def record_audit(session: object, **event: object) -> None:
            w.audited.append((event["action"], event["subject_id"]))

        monkeypatch.setattr(registry_module, "record_audit", record_audit)
        monkeypatch.setattr(registry_module, "read_artifact", read_artifact)
        monkeypatch.setattr(registry_module, "read_artifacts", read_artifacts)
        monkeypatch.setattr(registry_module, "RegistryRepository", Runs)
        monkeypatch.setattr(CompanyRepository, "get_or_create_by_cin", by_cin)
        yield w


# -- found once it is read ----------------------------------------------------


async def test_a_second_report_for_the_year_waits_and_the_first_stays_in_use(
    world: World,
) -> None:
    await world.file("first")
    link = await world.file("second")

    assert await world.used() == ["first"]
    assert (link.link_status, link.company_id) == ("awaiting_confirmation", "acme")
    assert await world.shown() == [("second", "awaiting_confirmation"), ("first", "linked")]
    view = await world.registry.report("second")
    assert view is not None and view.existing_report is not None
    assert view.existing_report.doc_id == "first"
    assert view.link_reason is not None
    assert "Acme Limited already has a Report for FY2024-25: first.pdf" in view.link_reason
    assert "stays in use until you confirm" in view.link_reason
    assert [r.doc_id for r in await world.registry.reports_awaiting_confirmation()] == ["second"]
    # Read again: still waiting, and said once.
    again = await world.registry.resolve_report("second")
    assert again.link_status == "awaiting_confirmation"
    assert world.audited == [("report.link_disputed", "second")]


async def test_confirming_that_it_replaces_the_first_makes_it_the_one_in_use(
    world: World,
) -> None:
    await world.file("first")
    await world.file("second")

    with pytest.raises(ReportExists) as asked:
        await world.registry.link_report("second", company_id="acme", invitee_id="ana")
    assert asked.value.existing.doc_id == "first"
    assert await world.used() == ["first"]
    with pytest.raises(ReportExists):  # naming some other Report confirms nothing
        await world.registry.link_report("second", company_id="acme", invitee_id="ana",
                                         replaces="second")

    view = await world.registry.link_report(
        "second", company_id="acme", invitee_id="ana", replaces="first")
    assert view is not None
    assert (view.link_status, view.link_method, view.existing_report) == (
        "linked", "confirmed_by_invitee", None)
    assert await world.shown() == [("second", "linked")]
    changes = await world.registry.report_changes("second")
    assert [c.action for c in changes] == ["replace_report", "confirm"]
    assert changes[0].detail["replaces"] == "first"
    # Neither goes back when read again.
    for doc_id in ("first", "second"):
        assert (await world.registry.resolve_report(doc_id)).link_status == "linked"
    assert await world.used() == ["second"]


async def test_the_older_upload_can_be_the_replacement(world: World) -> None:
    """Two uploads read out of order: the later one was filed first."""
    world.uploaded("older")
    await world.file("newer")
    world.reads("older", FY24)
    link = await world.registry.resolve_report("older")
    assert link.link_status == "awaiting_confirmation"
    assert await world.used() == ["newer"]

    await world.registry.link_report("older", company_id="acme", invitee_id="ana",
                                     replaces="newer")
    assert await world.used() == ["older"]
    assert await world.repo.replaced_documents("acme", among=["older", "newer"]) == {"newer"}
    # And back again.
    await world.registry.link_report("newer", company_id="acme", invitee_id="ana",
                                     replaces="older")
    assert await world.used() == ["newer"]
    assert await world.repo.replaced_documents("acme", among=["older", "newer"]) == {"older"}


async def test_correcting_the_year_of_the_waiting_report_files_it_there(world: World) -> None:
    await world.file("first")
    await world.file("taken", FY25)
    await world.file("second")

    # Onto another taken year: it replaces nothing, so it goes on waiting.
    view = await world.registry.correct_fiscal_year("second", fiscal_year=FY25, invitee_id="ana")
    assert view is not None and view.existing_report is not None
    assert (view.link_status, view.existing_report.doc_id) == ("awaiting_confirmation", "taken")

    view = await world.registry.correct_fiscal_year(
        "second", fiscal_year="FY2022-23", invitee_id="ana")
    assert view is not None
    assert (view.link_status, view.link_reason, view.candidates) == ("linked", "printed", None)
    assert sorted(await world.used()) == ["first", "second", "taken"]


async def test_a_waiting_report_whose_rival_has_gone_says_so_and_can_be_filed(
    world: World,
) -> None:
    await world.file("first")
    await world.file("second")
    await world.registry.correct_fiscal_year("first", fiscal_year=FY25, invitee_id="ana")

    view = await world.registry.report("second")
    assert view is not None and view.link_reason is not None
    assert view.existing_report is None
    assert "no longer stands there" in view.link_reason
    view = await world.registry.link_report("second", company_id="acme", invitee_id="ana")
    assert view is not None and view.link_status == "linked"


# -- the same Report, and different ones --------------------------------------


async def test_a_corrected_copy_of_the_same_report_is_its_next_version_unasked(
    world: World,
) -> None:
    await world.file("v1", key="acme-fy25")
    link = await world.file("v2", key="acme-fy25", version=2)
    assert link.link_status == "linked"
    assert await world.shown() == [("v2", "linked")]
    # The old version read again asks nothing either.
    assert (await world.registry.resolve_report("v1")).link_status == "linked"


async def test_a_new_version_that_lands_on_another_reports_year_waits_beside_its_own(
    world: World,
) -> None:
    await world.file("v1", key="k")
    await world.file("rival", FY25)
    link = await world.file("v2", FY25, key="k", version=2)
    assert link.link_status == "awaiting_confirmation"
    assert await world.used() == ["rival", "v1"]
    # Nor does it hide v1 from a question scoped to their `doc_key`.
    docs = DocumentRepository(world.s)  # type: ignore[arg-type]
    assert [d.id for d in await docs.latest_versions(doc_keys=["k"])] == ["v1"]


async def test_other_years_and_other_companies_do_not_clash(world: World) -> None:
    await world.file("a", FY24)
    assert (await world.file("b", FY25)).link_status == "linked"
    assert (await world.file("c", FY24, cin=OTHER)).link_status == "linked"
    assert (await world.file("undated", None)).link_status == "linked"
    assert (await world.file("undated2", None)).link_status == "linked"


# -- Reports that already clash -----------------------------------------------


async def test_reports_that_clashed_before_are_left_as_they_are(world: World) -> None:
    for doc_id in ("old", "new"):
        world.uploaded(doc_id, company_id="acme", fiscal_year=FY24, report_type="annual_report",
                       link_status="linked", link_method="cin")
        world.reads(doc_id, FY24)
    for doc_id in ("old", "new", "old"):  # reprocessed, or `fdi-companies backfill`
        assert (await world.registry.resolve_report(doc_id)).link_status == "linked"
    assert await world.used() == ["new"]
    assert world.audited == []
    # Their figures are not touched: no Invitee said one replaces the other.
    assert await world.repo.replaced_documents("acme", among=["old", "new"]) == set()
    # Confirming one where it is already filed asks nothing.
    view = await world.registry.link_report("old", company_id="acme", invitee_id="ana")
    assert view is not None and view.link_status == "linked"
    assert await world.used() == ["new"]


async def test_a_backfill_files_the_first_of_two_unfiled_reports_and_holds_the_other(
    world: World,
) -> None:
    for doc_id in ("a", "b"):
        world.uploaded(doc_id)
        world.reads(doc_id, FY24)
    assert [(await world.registry.resolve_report(d)).link_status for d in ("a", "b")] == [
        "linked", "awaiting_confirmation"]


# -- an Invitee files or corrects one onto a taken year -------------------------


async def test_filing_or_correcting_onto_a_taken_year_is_refused_until_confirmed(
    world: World,
) -> None:
    await world.file("standing")
    await world.file("unfiled", cin=None)
    await world.file("elsewhere", cin=OTHER)
    await world.file("next-year", FY25)

    for doc_id in ("unfiled", "elsewhere"):
        with pytest.raises(ReportExists):
            await world.registry.link_report(doc_id, company_id="acme", invitee_id="ana")
    with pytest.raises(ReportExists) as exc:
        await world.registry.correct_fiscal_year("next-year", fiscal_year=FY24,
                                                 invitee_id="ana")
    assert await world.used() == ["next-year", "standing"]
    assert await world.registry.report_changes("next-year") == []

    problem = refused(exc.value)
    assert problem.status_code == 409
    assert isinstance(problem.detail, dict)
    assert problem.detail["existing_report"].doc_id == "standing"
    assert "already has a Report for FY2024-25: standing.pdf" in problem.detail["message"]

    await world.registry.correct_fiscal_year("next-year", fiscal_year=FY24, invitee_id="ana",
                                             replaces="standing")
    assert await world.used() == ["next-year"]


async def test_a_report_filed_by_an_invitee_before_its_year_was_read_still_waits(
    world: World,
) -> None:
    await world.file("first")
    world.uploaded("second")
    await world.registry.link_report("second", company_id="acme", invitee_id="ana")
    world.reads("second", FY24)
    link = await world.registry.resolve_report("second")
    assert (link.link_status, link.company_id) == ("awaiting_confirmation", "acme")
    assert await world.used() == ["first"]


async def test_a_disputed_company_and_a_taken_year_are_both_said(world: World) -> None:
    await world.file("first")
    world.uploaded("second", company_id="acme", link_status="linked", report_type="annual_report",
                   link_method="asserted_by_invitee")
    world.reads("second", FY24, cin=OTHER)
    await world.registry.resolve_report("second")
    view = await world.registry.report("second")
    assert view is not None and view.link_reason is not None
    assert "prints the CIN" in view.link_reason and "already has a Report" in view.link_reason
    # A free year settles the year, not the Company.
    view = await world.registry.correct_fiscal_year("second", fiscal_year=FY25, invitee_id="ana")
    assert view is not None and view.link_status == "awaiting_confirmation"


# -- the year is stated at upload ---------------------------------------------


@pytest.fixture
def upload(world: World, monkeypatch: pytest.MonkeyPatch) -> Any:
    """`upload_into_company`, with intake's bytes and transaction faked."""

    class Session:
        async def __aenter__(self) -> AsyncOverSync:
            return world.s

        async def __aexit__(self, *exc: object) -> None: ...

    async def intake(*, pdf: bytes, filename: str, doc_key: str, on_created: Any,
                     **_: object) -> Document:
        docs = DocumentRepository(world.s)  # type: ignore[arg-type]
        checksum = filings.sha256_hex(pdf)
        found = await docs.get_by_checksum(checksum)
        if found is not None:
            return found
        doc = await docs.create(
            id=filename, checksum=checksum, filename=filename, byte_size=1,
            content_type="application/pdf", doc_key=doc_key,
            version=await docs.next_version(doc_key))
        await on_created(world.s, doc)
        return doc

    monkeypatch.setattr(filings, "intake_document", intake)

    async def _upload(name: str, *, fiscal_year: str | None = None, replaces: str | None = None,
                      body: str | None = None) -> Document:
        done = await upload_into_company(
            pdf=(body or name).encode(), filename=name, company_id="acme", invitee_id="ana",
            fiscal_year=fiscal_year, report_type="annual_report", replaces=replaces,
            session_factory=Session, store=None)  # type: ignore[arg-type]
        return done.doc

    return _upload


async def test_an_upload_stating_a_taken_year_is_refused_before_anything_is_stored(
    world: World, upload: Any,
) -> None:
    await upload("a.pdf", fiscal_year="2024-25")
    with pytest.raises(ReportExists) as asked:
        await upload("b.pdf", fiscal_year=FY24)
    assert asked.value.existing.doc_id == "a.pdf"
    assert world.s.sync.get(Document, "b.pdf") is None

    v2 = await upload("b.pdf", fiscal_year=FY24, replaces="a.pdf")
    first = world.s.sync.get(Document, "a.pdf")
    assert first is not None
    assert (v2.doc_key, v2.version) == (first.doc_key, 2)
    # A Report never replaces a third one by way of the one it names.
    await upload("c.pdf", fiscal_year=FY25)
    with pytest.raises(ReportExists):
        await upload("d.pdf", fiscal_year=FY25, replaces="a.pdf")


async def test_the_same_bytes_again_are_the_same_report_not_a_clash(upload: Any) -> None:
    await upload("a.pdf", fiscal_year=FY24)
    assert (await upload("copy.pdf", fiscal_year=FY24, body="a.pdf")).id == "a.pdf"


async def test_the_second_of_two_uploads_at_once_is_refused_under_the_lock(
    world: World, upload: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    await upload("a.pdf", fiscal_year=FY24)
    real, calls = CompanyRegistry.check_place, []

    async def blind_first(self: CompanyRegistry, *args: Any, **kw: Any) -> None:
        calls.append(kw)
        if len(calls) > 1:  # the first look ran before a.pdf was there
            await real(self, *args, **kw)

    monkeypatch.setattr(CompanyRegistry, "check_place", blind_first)
    with pytest.raises(ReportExists):
        await upload("b.pdf", fiscal_year=FY24)


async def test_an_upload_with_no_year_never_joins_another_report_by_its_filename(
    world: World, upload: Any,
) -> None:
    a = await upload("annual-report.pdf")
    world.reads(a.id, FY24)
    await world.registry.resolve_report(a.id)
    key = await world.registry.version_key(
        "acme", filename="annual-report.pdf", fiscal_year=None, report_type="annual_report")
    assert key != a.doc_key

    b = await upload("b.pdf")
    world.reads(b.id, FY24)
    assert (await world.registry.resolve_report(b.id)).link_status == "awaiting_confirmation"
    assert await world.used() == ["annual-report.pdf"]
