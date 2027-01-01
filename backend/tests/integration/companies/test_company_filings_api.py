"""`/api/v1/companies/{id}/reports`: uploading Reports INTO a Company, and
deleting them there (UX2, #83).

An upload wraps the one intake path, files the Report under the Company as
the uploading Invitee's assertion and queues its reading. Once the issuer
stage has read it, the CIN it prints either confirms the Company, says
nothing (the Invitee's word stands), or contradicts it -- then the Report
awaits confirmation under that Company, never silently re-filed. An upload
naming the Report it `replaces` is its next version (S2.6); one stating a
Fiscal year that already has a Report, without naming it, is refused (#183)."""

import uuid

import pytest
from sqlalchemy import select, text

from fdi.modules.companies import CompanyRegistry
from fdi.modules.documents.models import StageRun
from tests.integration.conftest import acme_report, fresh_cin, read_through

pytestmark = pytest.mark.integration


class Started:
    """What the API started reading since the test began."""

    def __init__(self, session_factory, before: set[str]) -> None:
        self._session_factory, self._before = session_factory, before

    async def steps(self) -> list[tuple[str, str]]:
        """Every (doc_id, stage) it queued, oldest first."""
        async with self._session_factory() as s:
            rows = await s.scalars(
                select(StageRun).where(StageRun.processing_run_id.is_not(None))
                .order_by(StageRun.created_at))
            return [(r.doc_id, r.stage_name) for r in rows if r.id not in self._before]


@pytest.fixture
async def started(session_factory, monkeypatch) -> Started:
    """The steps are queued for real; nothing is published."""
    from fdi.modules.documents import StepDispatcher

    async def publish_nothing(self) -> None: ...

    monkeypatch.setattr(StepDispatcher, "flush", publish_nothing)
    async with session_factory() as s:
        return Started(session_factory, set(await s.scalars(select(StageRun.id))))


def pdf(tag: str | None = None) -> bytes:
    return f"%PDF-1.7\n%fake-pdf-body-{tag or uuid.uuid4()}\n".encode()


async def create_company(client, *, name: str = "Acme Widgets Limited", cin: str | None = None,
                         **extra) -> dict:
    r = await client.post(
        "/api/v1/companies", json={"name": name, "cin": cin or fresh_cin(), **extra}
    )
    assert r.status_code == 201, r.text
    return r.json()


async def upload(client, company_id: str, body: bytes | None = None, *,
                 filename: str = "annual-report.pdf", **form: str):
    return await client.post(
        f"/api/v1/companies/{company_id}/reports",
        files={"file": (filename, body if body is not None else pdf(), "application/pdf")},
        data=form,
    )


async def resolve(session_factory, store, doc_id: str) -> None:
    """What the worker runs once the issuer stage completes."""
    async with session_factory() as s:
        await CompanyRegistry(s, store).resolve_report(doc_id)
        await s.commit()


async def changes(session_factory, doc_id: str) -> list[str]:
    async with session_factory() as s:
        rows = (await s.execute(
            text("SELECT action FROM report_link_change WHERE doc_id = :d ORDER BY at, id"),
            {"d": doc_id},
        )).all()
    return [r[0] for r in rows]


async def audit_actions(session_factory, doc_id: str) -> list[tuple[str, str, str | None]]:
    async with session_factory() as s:
        rows = (await s.execute(
            text("SELECT action, actor_kind, company_id FROM audit_event "
                 "WHERE subject_type = 'report' AND subject_id = :d ORDER BY occurred_at, id"),
            {"d": doc_id},
        )).all()
    return [(r[0], r[1], r[2]) for r in rows]


async def test_an_upload_files_the_report_under_the_company_and_starts_reading_it(
    make_client, invitee, session_factory, store, started
) -> None:
    async with make_client(invitee) as client:
        company = await create_company(client)
        r = await upload(client, company["id"], fiscal_year="2024-25")

    assert r.status_code == 201, r.text
    body = r.json()
    assert (body["created"], body["ingestion_started"]) == (True, True)
    report = body["report"]
    assert {k: report[k] for k in (
        "company_id", "link_status", "link_method", "fiscal_year", "fiscal_year_method",
        "period_start", "period_end", "report_type", "version", "filename",
        "processing_status",
    )} == {
        "company_id": company["id"], "link_status": "linked",
        "link_method": "asserted_by_invitee", "fiscal_year": "FY2024-25",
        "fiscal_year_method": "confirmed_by_invitee", "period_start": "2024-04-01",
        "period_end": "2025-03-31", "report_type": "annual_report", "version": 1,
        "filename": "annual-report.pdf", "processing_status": "processing",
    }
    assert report["uploaded_at"] is not None
    assert report["stages_total"] > 0
    doc_id = report["doc_id"]
    assert await started.steps() == [(doc_id, "ocr")]
    assert await changes(session_factory, doc_id) == ["assert_company"]
    assert await audit_actions(session_factory, doc_id) == [
        ("report.uploaded", "user", company["id"])
    ]

    # Read: the Report prints this Company's CIN, which confirms the upload.
    await read_through(session_factory, store, doc_id, lines=acme_report(company["cin"]))
    await resolve(session_factory, store, doc_id)
    async with make_client(invitee) as client:
        listed = (await client.get(f"/api/v1/companies/{company['id']}/reports")).json()
    (filed,) = listed["reports"]
    assert (filed["doc_id"], filed["link_status"], filed["link_method"]) == (
        doc_id, "linked", "cin")
    # The Invitee's Fiscal year stands: the Report prints none.
    assert (filed["fiscal_year"], filed["fiscal_year_method"]) == (
        "FY2024-25", "confirmed_by_invitee")


async def test_three_years_uploaded_at_once_list_newest_fiscal_year_first(
    make_client, invitee, started
) -> None:
    async with make_client(invitee) as client:
        company = await create_company(client)
        for fy in ("FY2023-24", "FY2025-26", "FY2024-25"):
            r = await upload(client, company["id"], filename=f"ar-{fy}.pdf", fiscal_year=fy)
            assert r.status_code == 201, r.text
        reports = (await client.get(f"/api/v1/companies/{company['id']}/reports")).json()
        companies = (await client.get("/api/v1/companies")).json()["companies"]

    assert [r["fiscal_year"] for r in reports["reports"]] == [
        "FY2025-26", "FY2024-25", "FY2023-24"]
    assert len(await started.steps()) == 3
    (listed,) = [c for c in companies if c["id"] == company["id"]]
    assert (listed["report_count"], listed["latest_fiscal_year"]) == (3, "FY2025-26")
    assert listed["last_activity_at"] is not None


async def test_a_report_printing_another_companys_cin_awaits_confirmation_under_this_one(
    make_client, invitee, session_factory, store, started
) -> None:
    async with make_client(invitee) as client:
        acme = await create_company(client)
        other = await create_company(client, name="Other Industries Limited")
        r = await upload(client, acme["id"], fiscal_year="FY2024-25")
    doc_id = r.json()["report"]["doc_id"]

    await read_through(session_factory, store, doc_id, lines=[
        "Other Industries Limited had a record year.",
        f"Other Industries Limited CIN: {other['cin']} Registered Office: Pune",
    ])
    await resolve(session_factory, store, doc_id)
    # Read again (a reprocess): the dispute is recorded once, not twice.
    await resolve(session_factory, store, doc_id)

    async with make_client(invitee) as client:
        reports = (await client.get(f"/api/v1/companies/{acme['id']}/reports")).json()
        awaiting = (await client.get("/api/v1/reports/awaiting-confirmation")).json()
    (report,) = reports["reports"]
    assert (report["company_id"], report["link_status"], report["link_method"]) == (
        acme["id"], "awaiting_confirmation", "asserted_by_invitee")
    assert other["cin"] in report["link_reason"]
    assert "Other Industries Limited" in report["link_reason"]
    assert [c["id"] for c in report["candidates"]["companies"]][:2] == [acme["id"], other["id"]]
    assert other["cin"] in [c["cin"] for c in report["candidates"]["cins"]]
    assert doc_id in [a["doc_id"] for a in awaiting["reports"]]
    assert await changes(session_factory, doc_id) == ["assert_company", "cin_mismatch"]
    assert await audit_actions(session_factory, doc_id) == [
        ("report.uploaded", "user", acme["id"]),
        ("report.link_disputed", "system", acme["id"]),
    ]
    # Not researched as Acme's while disputed.
    async with session_factory() as s:
        scoped = await CompanyRegistry(s, store).report_documents(acme["id"])
    assert doc_id not in [d.id for d in scoped]

    # The S2.3 flow settles it: an Invitee files it under the other Company.
    async with make_client(invitee) as client:
        moved = await client.put(
            f"/api/v1/reports/{doc_id}/company", json={"company_id": other["id"]}
        )
    assert moved.status_code == 200
    assert (moved.json()["company_id"], moved.json()["link_status"],
            moved.json()["link_method"]) == (other["id"], "linked", "confirmed_by_invitee")
    await resolve(session_factory, store, doc_id)
    async with make_client(invitee) as client:
        after = (await client.get(f"/api/v1/reports/{doc_id}")).json()
    assert (after["company_id"], after["link_method"]) == (other["id"], "confirmed_by_invitee")


async def test_a_report_printing_no_cin_stays_where_the_invitee_uploaded_it(
    make_client, invitee, session_factory, store, started
) -> None:
    async with make_client(invitee) as client:
        company = await create_company(client)
        r = await upload(client, company["id"])
    doc_id = r.json()["report"]["doc_id"]

    await read_through(session_factory, store, doc_id, lines=[
        "A year of steady growth.", "for the year ended 31st March 2025",
    ])
    await resolve(session_factory, store, doc_id)

    async with make_client(invitee) as client:
        report = (await client.get(f"/api/v1/reports/{doc_id}")).json()
    assert (report["company_id"], report["link_status"], report["link_method"]) == (
        company["id"], "linked", "asserted_by_invitee")
    # No Fiscal year was given, so the one the Report prints is read.
    assert (report["fiscal_year"], report["fiscal_year_method"]) == ("FY2024-25", None)


async def test_a_year_already_filed_is_refused_until_the_upload_names_what_it_replaces(
    make_client, invitee, session_factory, store, started
) -> None:
    async with make_client(invitee) as client:
        company = await create_company(client)
        first = (await upload(client, company["id"], fiscal_year="FY2024-25")).json()["report"]
        body = pdf()
        asked = await upload(client, company["id"], body, filename="corrected.pdf",
                             fiscal_year="2024-25")
        unchanged = (await client.get(f"/api/v1/companies/{company['id']}/reports")).json()
        second = await upload(client, company["id"], body, filename="corrected.pdf",
                              fiscal_year="FY2024-25", replaces=first["doc_id"])
        third = await upload(client, company["id"], filename="again.pdf",
                             replaces=second.json()["report"]["doc_id"])
        history = (await client.get(f"/api/v1/companies/{company['id']}/reports")).json()

    assert asked.status_code == 409
    assert asked.headers["content-type"] == "application/problem+json"
    assert asked.json()["existing_report"]["doc_id"] == first["doc_id"]
    assert "already has a Report for FY2024-25: annual-report.pdf" in asked.json()["detail"]
    assert [r["doc_id"] for r in unchanged["reports"]] == [first["doc_id"]]
    assert len(await started.steps()) == 3
    assert second.status_code == 201, second.text
    assert third.status_code == 201, third.text
    v2, v3 = second.json()["report"], third.json()["report"]
    assert (v2["doc_key"], v2["version"]) == (first["doc_key"], 2)
    assert (v3["doc_key"], v3["version"]) == (first["doc_key"], 3)
    # The history shows that year once: its newest version.
    assert [(r["doc_id"], r["version"]) for r in history["reports"]] == [(v3["doc_id"], 3)]


async def test_a_report_read_onto_a_year_already_filed_waits_and_is_confirmed(
    make_client, invitee, session_factory, store, started
) -> None:
    async with make_client(invitee) as client:
        company = await create_company(client)
        first = (await upload(client, company["id"], fiscal_year="FY2024-25")).json()["report"]
        # No year stated, so the clash shows only once the Report is read.
        second = (await upload(client, company["id"])).json()["report"]
    await read_through(session_factory, store, second["doc_id"], lines=[
        *acme_report(company["cin"]), "for the year ended 31st March 2025"])
    await resolve(session_factory, store, second["doc_id"])

    url = f"/api/v1/reports/{second['doc_id']}/company"
    async with make_client(invitee) as client:
        waiting = (await client.get(f"/api/v1/reports/{second['doc_id']}")).json()
        listed = [c for c in (await client.get("/api/v1/companies")).json()["companies"]
                  if c["id"] == company["id"]]
        refused = await client.put(url, json={"company_id": company["id"]})
        confirmed = await client.put(
            url, json={"company_id": company["id"], "replaces": first["doc_id"]})
        reports = (await client.get(f"/api/v1/companies/{company['id']}/reports")).json()

    assert (waiting["link_status"], waiting["company_id"]) == (
        "awaiting_confirmation", company["id"])
    assert waiting["existing_report"]["doc_id"] == first["doc_id"]
    assert listed[0]["report_count"] == 1
    assert refused.status_code == 409
    assert refused.json()["existing_report"]["doc_id"] == first["doc_id"]
    assert confirmed.status_code == 200, confirmed.text
    assert (confirmed.json()["link_status"], confirmed.json()["existing_report"]) == (
        "linked", None)
    assert [r["doc_id"] for r in reports["reports"]] == [second["doc_id"]]
    assert await changes(session_factory, second["doc_id"]) == [
        "assert_company", "replace_report", "confirm"]
    assert [a for a, _, _ in await audit_actions(session_factory, second["doc_id"])] == [
        "report.uploaded", "report.link_disputed", "report.link_confirmed"]


async def test_the_same_bytes_again_is_the_same_report_and_starts_nothing(
    make_client, invitee, started
) -> None:
    body = pdf()
    async with make_client(invitee) as client:
        company = await create_company(client)
        other = await create_company(client, name="Other Limited")
        first = await upload(client, company["id"], body)
        again = await upload(client, company["id"], body)
        elsewhere = await upload(client, other["id"], body)

    assert first.status_code == 201
    assert again.status_code == 200
    assert again.json()["report"]["doc_id"] == first.json()["report"]["doc_id"]
    assert (again.json()["created"], again.json()["ingestion_started"]) == (False, False)
    assert len(await started.steps()) == 1
    assert elsewhere.status_code == 409


async def test_uploads_that_cannot_be_filed_are_refused_and_store_nothing(
    make_client, invitee, started
) -> None:
    async with make_client(invitee) as client:
        company = await create_company(client)
        unknown = await upload(client, str(uuid.uuid4()))
        bad_year = await upload(client, company["id"], fiscal_year="last year")
        bad_type = await upload(client, company["id"], report_type="tax_return")
        not_ours = await upload(client, company["id"], replaces=str(uuid.uuid4()))
        not_pdf = await client.post(
            f"/api/v1/companies/{company['id']}/reports",
            files={"file": ("notes.txt", b"hello", "text/plain")},
        )
        reports = (await client.get(f"/api/v1/companies/{company['id']}/reports")).json()

    assert unknown.status_code == 404
    assert (bad_year.status_code, bad_type.status_code, not_ours.status_code) == (422, 422, 422)
    assert not_pdf.status_code == 415
    assert reports["reports"] == []
    assert await started.steps() == []


async def test_a_report_is_deleted_from_within_its_company_only(
    make_client, invitee, session_factory, started
) -> None:
    async with make_client(invitee) as client:
        company = await create_company(client)
        other = await create_company(client, name="Other Limited")
        doc_id = (await upload(client, company["id"], fiscal_year="FY2024-25")).json()[
            "report"]["doc_id"]
        wrong = await client.delete(f"/api/v1/companies/{other['id']}/reports/{doc_id}")
        gone = await client.delete(f"/api/v1/companies/{company['id']}/reports/{doc_id}")
        again = await client.delete(f"/api/v1/companies/{company['id']}/reports/{doc_id}")
        reports = (await client.get(f"/api/v1/companies/{company['id']}/reports")).json()
        listed = [c for c in (await client.get("/api/v1/companies")).json()["companies"]
                  if c["id"] == company["id"]]

    assert (wrong.status_code, gone.status_code, again.status_code) == (404, 204, 404)
    assert reports["reports"] == []
    assert listed[0]["report_count"] == 0
    assert [a for a, _, _ in await audit_actions(session_factory, doc_id)] == [
        "report.uploaded", "report.deleted"]
    async with session_factory() as s:
        recorded = set(await s.scalars(text(
            "SELECT details->>'checksum' FROM audit_event "
            "WHERE subject_type = 'report' AND subject_id = :d"), {"d": doc_id}))
    assert len(recorded) == 1 and None not in recorded, "it names the PDF, as the upload does"


async def test_a_company_is_created_with_its_sector_and_aliases_or_not_at_all(
    make_client, invitee
) -> None:
    alias = f"Acme {uuid.uuid4().hex[:8]}"
    async with make_client(invitee) as client:
        company = await create_company(client, sector="Industrials", aliases=[alias])
        identifiers = (await client.get(
            f"/api/v1/companies/{company['id']}/identifiers")).json()["identifiers"]
        clash = await client.post("/api/v1/companies", json={
            "name": "Copycat Limited", "cin": fresh_cin(), "aliases": [alias]})
        found = (await client.get("/api/v1/companies", params={"q": "Copycat"})).json()
        cleared = await client.patch(
            f"/api/v1/companies/{company['id']}", json={"sector": None})
        renamed = await client.patch(
            f"/api/v1/companies/{company['id']}", json={"name": "Acme Widgets Ltd"})

    assert company["sector"] == "Industrials"
    assert [(i["type"], i["value"]) for i in identifiers] == [("alias", alias)]
    assert clash.status_code == 409
    assert found["companies"] == []
    assert cleared.json()["sector"] is None
    assert renamed.json()["sector"] is None


async def test_the_company_list_counts_each_fiscal_year_once_without_a_query_per_company(
    make_client, invitee, session_factory, started
) -> None:
    from sqlalchemy import event
    from sqlalchemy.engine import Engine

    async with make_client(invitee) as client:
        a = await create_company(client)
        b = await create_company(client, name="Beta Limited")
        await upload(client, a["id"], fiscal_year="FY2023-24")
        first = (await upload(client, a["id"], fiscal_year="FY2024-25")).json()["report"]
        # A corrected copy of FY2024-25: still one Report for that year.
        fixed = await upload(client, a["id"], filename="fixed.pdf", fiscal_year="FY2024-25",
                             replaces=first["doc_id"])
        assert fixed.status_code == 201, fixed.text

        statements: list[str] = []

        def count(conn, cursor, statement, *args) -> None:
            statements.append(statement)

        event.listen(Engine, "before_cursor_execute", count)
        try:
            listed = (await client.get("/api/v1/companies")).json()["companies"]
        finally:
            event.remove(Engine, "before_cursor_execute", count)

    by_id = {c["id"]: c for c in listed}
    assert (by_id[a["id"]]["report_count"], by_id[a["id"]]["latest_fiscal_year"]) == (
        2, "FY2024-25")
    assert (by_id[b["id"]]["report_count"], by_id[b["id"]]["latest_fiscal_year"]) == (0, None)
    assert by_id[b["id"]]["last_activity_at"] is not None
    # Auth, the Company rows and one summary statement -- however many
    # Companies the shared test database holds by now.
    assert len(statements) <= 6, statements
    assert len(by_id) > 2
