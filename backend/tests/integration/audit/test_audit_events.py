"""Audit events (UX7, #88, ADR-0018), end to end against real Postgres.

* `record_audit` writes in the caller's transaction: commit keeps the row,
  rollback leaves none -- also through a request that fails after recording.
* The table is append-only: UPDATE, DELETE and TRUNCATE are refused.
* `/api/v1/audit-events`: own events for an Invitee, every event for an
  admin; filters, cursor pages, one event with its subject, CSV/JSON export.
* `fdi-audit backfill` copies history once; re-running inserts nothing.

That every `@audited` route writes exactly one row per request is checked
for every integration test by the sentinel in `conftest.py`.
"""

from __future__ import annotations

import csv
import hashlib
import io
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from fdi.modules.audit.domain.events import ActorKind, AuditPath
from fdi.modules.audit.models import AuditEventRow
from fdi.modules.audit.repositories.events import record_audit
from fdi.modules.identity.repository import UserRepository

pytestmark = pytest.mark.integration

EVENTS = "/api/v1/audit-events"


async def _user_id(session_factory, creds: tuple[str, str]) -> str:
    async with session_factory() as s:
        user = await UserRepository(s).get_by_email(creds[0])
        assert user is not None
        return user.id


async def _make_admin(session_factory, creds: tuple[str, str]) -> str:
    async with session_factory() as s:
        repo = UserRepository(s)
        user = await repo.get_by_email(creds[0])
        assert user is not None
        await repo.set_admin(user.id, admin=True)
        await s.commit()
        return user.id


async def _rows(session_factory, **where: object) -> list[AuditEventRow]:
    async with session_factory() as s:
        stmt = select(AuditEventRow)
        for column, value in where.items():
            stmt = stmt.where(getattr(AuditEventRow, column) == value)
        return list((await s.execute(stmt.order_by(AuditEventRow.occurred_at))).scalars())


def _cin() -> str:
    from tests.integration.conftest import fresh_cin

    return fresh_cin()


# -- the port ------------------------------------------------------------------


async def test_an_event_commits_with_its_change_and_rolls_back_with_it(
    session_factory, invitee
) -> None:
    user_id = await _user_id(session_factory, invitee)
    kept, dropped = str(uuid.uuid4()), str(uuid.uuid4())
    async with session_factory() as s:
        record_audit(s, action="company.created", path=AuditPath.FILINGS,
                     subject_type="company", subject_id=kept, user_id=user_id,
                     actor_kind=ActorKind.USER, summary="kept")
        await s.commit()
    async with session_factory() as s:
        record_audit(s, action="company.created", path=AuditPath.FILINGS,
                     subject_type="company", subject_id=dropped, user_id=user_id,
                     actor_kind=ActorKind.USER, summary="dropped")
        await s.flush()  # even a flushed row goes with the rollback
        await s.rollback()

    assert [r.summary for r in await _rows(session_factory, subject_id=kept)] == ["kept"]
    assert await _rows(session_factory, subject_id=dropped) == []


async def test_a_request_that_fails_after_recording_leaves_no_event_and_no_change(
    make_client, invitee, session_factory, monkeypatch
) -> None:
    """The route records, then something fails before its commit: the
    Company and its Audit event are both gone."""
    import fdi.modules.companies.routers.companies as companies

    real = companies.record_audit

    def record_then_fail(*args, **kwargs):  # type: ignore[no-untyped-def]
        real(*args, **kwargs)
        raise RuntimeError("boom after recording")

    monkeypatch.setattr(companies, "record_audit", record_then_fail)
    cin = _cin()
    async with make_client(invitee) as client:
        with pytest.raises(RuntimeError):
            await client.post("/api/v1/companies", json={"name": "Doomed Ltd", "cin": cin})
    async with session_factory() as s:
        company = (await s.execute(text("SELECT id FROM company WHERE cin = :c"),
                                   {"c": cin})).first()
        events = (await s.execute(text(
            "SELECT count(*) FROM audit_event WHERE summary LIKE '%Doomed Ltd%'"))).scalar()
    assert company is None
    assert events == 0


async def test_the_table_is_append_only(session_factory, invitee) -> None:
    user_id = await _user_id(session_factory, invitee)
    async with session_factory() as s:
        row = record_audit(s, action="workspace.created", path=AuditPath.RESEARCH,
                           subject_type="workspace", subject_id=str(uuid.uuid4()),
                           user_id=user_id, actor_kind=ActorKind.USER, summary="x")
        await s.commit()
        event_id = row.id
    for statement in (
        "UPDATE audit_event SET summary = 'rewritten' WHERE id = :id",
        "DELETE FROM audit_event WHERE id = :id",
        "TRUNCATE audit_event",
    ):
        async with session_factory() as s:
            with pytest.raises(DBAPIError, match="append-only"):
                await s.execute(text(statement), {"id": event_id})
            await s.rollback()
    assert len(await _rows(session_factory, id=event_id)) == 1


async def test_details_are_bounded(session_factory, invitee) -> None:
    user_id = await _user_id(session_factory, invitee)
    subject = str(uuid.uuid4())
    async with session_factory() as s:
        record_audit(s, action="schema.draft_edited", path=AuditPath.SCHEMA,
                     subject_type="extraction_schema", subject_id=subject, user_id=user_id,
                     actor_kind=ActorKind.USER, summary="big",
                     details={"ids": [str(uuid.uuid4()) for _ in range(2_000)], "n": 1})
        await s.commit()
    (row,) = await _rows(session_factory, subject_id=subject)
    assert row.details == {"n": 1, "_truncated": ["ids"]}


# -- the routes write them -------------------------------------------------------


async def test_curating_a_company_writes_one_event_per_change(
    make_client, invitee, session_factory
) -> None:
    cin = _cin()
    async with make_client(invitee) as client:
        created = (await client.post("/api/v1/companies",
                                     json={"name": "Audit Widgets Ltd", "cin": cin})).json()
        cid = created["id"]
        await client.patch(f"/api/v1/companies/{cid}", json={"name": "Audit Widgets Limited"})
        ident = (await client.post(f"/api/v1/companies/{cid}/identifiers",
                                   json={"type": "alias", "value": f"AW{cid[:6]}"})).json()
        await client.delete(f"/api/v1/companies/{cid}/identifiers/{ident['id']}")
        refused = await client.post("/api/v1/companies",
                                    json={"name": "Duplicate", "cin": cin})

    assert refused.status_code == 409
    rows = await _rows(session_factory, company_id=cid)
    assert [r.action for r in rows] == [
        "company.created", "company.updated", "company.identifier_added",
        "company.identifier_removed",
    ]
    user_id = await _user_id(session_factory, invitee)
    assert {(r.user_id, r.actor_kind, r.path, r.subject_type, r.subject_id) for r in rows} == {
        (user_id, "user", "filings", "company", cid)}
    assert rows[0].summary == "created Company Audit Widgets Ltd"
    assert rows[3].details["type"] == "alias"
    assert all(r.request_id for r in rows)


async def test_confirming_and_correcting_a_report(
    make_client, invitee, session_factory, filed_report
) -> None:
    doc_id = filed_report["doc_id"]
    async with make_client(invitee) as client:
        other = (await client.post("/api/v1/companies",
                                   json={"name": "Other Co Ltd", "cin": _cin()})).json()
        await client.put(f"/api/v1/reports/{doc_id}/company",
                         json={"company_id": filed_report["company_id"]})
        await client.put(f"/api/v1/reports/{doc_id}/company", json={"company_id": other["id"]})
        await client.put(f"/api/v1/reports/{doc_id}/fiscal-year",
                         json={"fiscal_year": "FY2023-24"})
    rows = await _rows(session_factory, subject_type="report", subject_id=doc_id)
    assert [r.action for r in rows] == [
        "report.link_confirmed", "report.link_corrected", "report.fiscal_year_corrected"]
    assert rows[1].details["company_id"] == [filed_report["company_id"], other["id"]]
    assert rows[1].company_id == other["id"]
    assert rows[2].details["fiscal_year"][1] == "FY2023-24"


async def test_a_workspace_keeps_its_history_after_it_is_deleted(
    make_client, invitee, session_factory, filed_report
) -> None:
    async with make_client(invitee) as client:
        ws = (await client.post("/api/v1/workspaces", json={"name": "Audited"})).json()
        base = f"/api/v1/workspaces/{ws['id']}"
        await client.patch(base, json={"name": "Audited too"})
        await client.put(f"{base}/companies/{filed_report['company_id']}")
        await client.delete(f"{base}/companies/{filed_report['company_id']}")
        await client.delete(base)
        detail = (await client.get(EVENTS, params={"subject_type": "workspace",
                                                   "subject_id": ws["id"]})).json()
        one = (await client.get(f"{EVENTS}/{detail['events'][0]['id']}")).json()

    assert [e["action"] for e in detail["events"]] == [
        "workspace.deleted", "workspace.company_removed", "workspace.company_added",
        "workspace.renamed", "workspace.created"]
    assert {e["workspace_id"] for e in detail["events"]} == {ws["id"]}
    assert one["subject"] == {"type": "workspace", "id": ws["id"], "exists": False,
                              "label": None, "attributes": {}}


async def test_uploading_and_deleting_a_report(make_client, invitee, session_factory) -> None:
    pdf = b"%PDF-1.4 audit " + uuid.uuid4().bytes
    async with make_client(invitee) as client:
        up = await client.post("/documents", files={"file": ("a.pdf", pdf, "application/pdf")},
                               data={"doc_key": f"audit-{uuid.uuid4()}"})
        again = await client.post("/documents",
                                  files={"file": ("a.pdf", pdf, "application/pdf")})
        doc_id = up.json()["id"]
        gone = await client.delete(f"/documents/{doc_id}")
    assert up.status_code == again.status_code == 201
    assert gone.status_code == 204
    rows = await _rows(session_factory, subject_type="report", subject_id=doc_id)
    assert [r.action for r in rows] == ["report.uploaded", "report.deleted"]
    assert rows[0].details["filename"] == "a.pdf"
    assert rows[1].details["checksum"] == hashlib.sha256(pdf).hexdigest()


async def test_schema_changes_are_audited(make_client, invitee, session_factory) -> None:
    async with make_client(invitee) as client:
        sc = (await client.post("/api/v1/extraction-schemas",
                                json={"name": f"Audit schema {uuid.uuid4().hex[:6]}"})).json()
        base = f"/api/v1/extraction-schemas/{sc['id']}"
        await client.patch(base, json={"description": "for the audit test"})
        draft = (await client.post(f"{base}/draft/fields", json={
            "revision": 0, "field": {"name": "Revenue"}})).json()
        published = await client.post(f"{base}/draft/publish",
                                      json={"revision": draft["revision"], "notes": "a change"})
        forked = (await client.post("/api/v1/extraction-schemas", json={
            "name": "Fork", "copy_from": {"schema_id": sc["id"]}})).json()
    assert published.status_code == 201, published.text
    rows = await _rows(session_factory, subject_type="extraction_schema", subject_id=sc["id"])
    assert [r.action for r in rows] == [
        "schema.created", "schema.updated", "schema.draft_edited", "schema.published"]
    assert rows[3].summary.startswith("published version 1 of Audit schema")
    (fork,) = await _rows(session_factory, subject_id=forked["id"])
    assert fork.action == "schema.forked"
    assert fork.details["copied_from"] == sc["id"]


# -- the API -----------------------------------------------------------------------


async def test_an_invitee_sees_only_their_own_events_and_an_admin_sees_all(
    make_client, invitee, another_invitee, session_factory
) -> None:
    async with make_client(invitee) as mine:
        a = (await mine.post("/api/v1/workspaces", json={"name": "Mine"})).json()
    async with make_client(another_invitee) as theirs:
        b = (await theirs.post("/api/v1/workspaces", json={"name": "Theirs"})).json()
        their_event = (await theirs.get(EVENTS, params={"subject_id": b["id"]})).json()

    other_id = await _user_id(session_factory, another_invitee)
    async with make_client(invitee) as mine:
        own = (await mine.get(EVENTS, params={"path": "research", "limit": 200})).json()
        asked_for_other = (await mine.get(EVENTS, params={"user_id": other_id})).json()
        hidden = await mine.get(f"{EVENTS}/{their_event['events'][0]['id']}")

    me = await _user_id(session_factory, invitee)
    assert own["all_users"] is False
    assert {e["user_id"] for e in own["events"]} == {me}
    assert a["id"] in {e["subject_id"] for e in own["events"]}
    assert asked_for_other["events"] == []
    assert hidden.status_code == 404

    await _make_admin(session_factory, invitee)
    async with make_client(invitee) as admin:
        everyone = (await admin.get(EVENTS, params={"user_id": other_id})).json()
        seen = await admin.get(f"{EVENTS}/{their_event['events'][0]['id']}")
    assert everyone["all_users"] is True
    assert b["id"] in {e["subject_id"] for e in everyone["events"]}
    assert seen.status_code == 200
    assert seen.json()["user_email"] == another_invitee[0]


async def test_filters_and_cursor_pages(make_client, invitee, session_factory) -> None:
    start = datetime.now(UTC) - timedelta(seconds=1)
    async with make_client(invitee) as client:
        ids = [(await client.post("/api/v1/workspaces", json={"name": f"W{i}"})).json()["id"]
               for i in range(5)]
        await client.patch(f"/api/v1/workspaces/{ids[0]}", json={"name": "renamed"})
        pages, cursor = [], None
        while True:
            params: dict[str, object] = {"action": "workspace.created", "limit": 2,
                                         "from": start.isoformat()}
            if cursor:
                params["cursor"] = cursor
            page = (await client.get(EVENTS, params=params)).json()
            pages.append([e["subject_id"] for e in page["events"]])
            cursor = page["next_cursor"]
            if cursor is None:
                break
        by_prefix = (await client.get(EVENTS, params={"action": "workspace",
                                                      "from": start.isoformat()})).json()
        future = (await client.get(EVENTS, params={
            "to": start.isoformat(), "subject_id": ids[0]})).json()
        bad_cursor = await client.get(EVENTS, params={"cursor": "nonsense"})
        naive = await client.get(EVENTS, params={"from": "2026-01-01T00:00:00"})

    assert [len(p) for p in pages] == [2, 2, 1]
    assert [i for p in pages for i in p] == list(reversed(ids))  # newest first
    assert len(by_prefix["events"]) == 6
    assert by_prefix["events"][0]["action"] == "workspace.renamed"
    assert future["events"] == []
    assert bad_cursor.status_code == 422
    assert naive.status_code == 422


async def test_export_as_csv_and_json(make_client, invitee) -> None:
    async with make_client(invitee) as client:
        ws = (await client.post("/api/v1/workspaces", json={"name": "=cmd|' /C calc'!A0"})).json()
        as_csv = await client.get(f"{EVENTS}/export", params={"subject_id": ws["id"]})
        as_json = await client.get(f"{EVENTS}/export",
                                   params={"subject_id": ws["id"], "format": "json"})
    assert as_csv.status_code == 200
    assert as_csv.headers["content-type"].startswith("text/csv")
    assert as_csv.headers["x-audit-truncated"] == "false"
    rows = list(csv.DictReader(io.StringIO(as_csv.text)))
    assert [r["action"] for r in rows] == ["workspace.created"]
    assert rows[0]["subject_id"] == ws["id"]
    assert as_json.json()["events"][0]["subject_id"] == ws["id"]


async def test_one_event_links_its_agent_run_without_copying_its_events(
    make_client, invitee, session_factory
) -> None:
    from fdi.modules.agents.models import AgentRunRow

    user_id = await _user_id(session_factory, invitee)
    run_id = str(uuid.uuid4())
    async with session_factory() as s:
        s.add(AgentRunRow(
            id=run_id, user_id=user_id, graph="supervisor", request="What was PAT?",
            params={}, status="completed", budget={}, correlation_id=str(uuid.uuid4()),
            activity_summary={"events": {"tool.called": 3}}))
        await s.flush()
        row = record_audit(s, action="agent_run.cancelled", path=AuditPath.RESEARCH,
                           subject_type="agent_run", subject_id=run_id, user_id=user_id,
                           actor_kind=ActorKind.USER, summary="cancelled",
                           details={"agent_run_id": run_id})
        await s.commit()
        event_id = row.id
    async with make_client(invitee) as client:
        got = (await client.get(f"{EVENTS}/{event_id}")).json()
    assert got["subject"]["exists"] is True
    assert got["subject"]["attributes"]["status"] == "completed"
    assert got["agent_run"]["id"] == run_id
    assert got["agent_run"]["activity_summary"] == {"events": {"tool.called": 3}}
    assert got["agent_run"]["events_path"] == f"/api/v1/agent-runs/{run_id}/events"
    assert got["agent_run"]["approvals"] == []


# -- free-text search and run lookup (#89) -----------------------------------------


async def test_free_text_search_over_summary_and_action(
    make_client, invitee, another_invitee
) -> None:
    start = datetime.now(UTC) - timedelta(seconds=1)
    tag = uuid.uuid4().hex[:8]
    async with make_client(invitee) as client:
        a = (await client.post("/api/v1/workspaces", json={"name": f"Steel {tag}"})).json()
        b = (await client.post("/api/v1/workspaces", json={"name": f"100% Cement {tag}"})).json()
        await client.patch(f"/api/v1/workspaces/{a['id']}", json={"name": f"Iron {tag}"})
        since = {"from": start.isoformat()}
        by_summary = (await client.get(EVENTS, params={"q": f"STEEL {tag}"} | since)).json()
        by_action = (await client.get(EVENTS, params={"q": "RENAMED"} | since)).json()
        # LIKE's wildcards match only themselves: `%` is not "anything".
        percent = (await client.get(EVENTS, params={"q": "100% c"} | since)).json()
        wildcard = (await client.get(EVENTS, params={"q": f"%{tag}"} | since)).json()
        underscore = (await client.get(EVENTS, params={"q": "workspace_"} | since)).json()
        blank = (await client.get(EVENTS, params={"q": "   "} | since)).json()
        exported = await client.get(f"{EVENTS}/export", params={"q": f"cement {tag}"} | since)
        too_long = await client.get(EVENTS, params={"q": "x" * 201})
    async with make_client(another_invitee) as theirs:
        not_theirs = (await theirs.get(EVENTS, params={"q": tag})).json()

    # The created and the renamed event both name "Steel"; both are about `a`.
    assert {e["subject_id"] for e in by_summary["events"]} == {a["id"]}
    assert len(by_summary["events"]) == 2
    assert [e["action"] for e in by_action["events"]] == ["workspace.renamed"]
    assert {e["subject_id"] for e in percent["events"]} == {b["id"]}
    assert wildcard["events"] == []
    assert underscore["events"] == []
    assert len(blank["events"]) == 3
    rows = list(csv.DictReader(io.StringIO(exported.text)))
    assert [r["subject_id"] for r in rows] == [b["id"]]
    assert too_long.status_code == 422
    # The access rule still holds: someone else's matching events stay hidden.
    assert not_theirs["events"] == []


async def test_events_about_one_agent_run(make_client, invitee, another_invitee,
                                          session_factory) -> None:
    from fdi.modules.agents.models import AgentApprovalRow, AgentRunRow

    user_id = await _user_id(session_factory, invitee)
    run_id, approval_id = str(uuid.uuid4()), str(uuid.uuid4())
    async with session_factory() as s:
        s.add(AgentRunRow(
            id=run_id, user_id=user_id, graph="supervisor", request="What was PAT?",
            params={}, status="completed", budget={}, correlation_id=str(uuid.uuid4())))
        await s.flush()
        s.add(AgentApprovalRow(
            id=approval_id, run_id=run_id, tool_call_key="k1", action="run_extraction",
            arguments_summary="cells=4", status="approved", decided_by=user_id,
            decided_at=datetime.now(UTC)))
        asked = record_audit(s, action="conversation.message_posted", path=AuditPath.RESEARCH,
                             subject_type="conversation", subject_id=str(uuid.uuid4()),
                             user_id=user_id, actor_kind=ActorKind.USER,
                             summary="asked: What was PAT?",
                             details={"agent_run_id": run_id, "question": "What was PAT?"})
        decided = record_audit(s, action="approval.decided", path=AuditPath.RESEARCH,
                               subject_type="agent_approval", subject_id=approval_id,
                               user_id=user_id, actor_kind=ActorKind.USER,
                               summary="approved the agent's request to run_extraction",
                               details={"agent_run_id": run_id, "decision": "approved"})
        cancelled = record_audit(s, action="agent_run.cancelled", path=AuditPath.RESEARCH,
                                 subject_type="agent_run", subject_id=run_id, user_id=user_id,
                                 actor_kind=ActorKind.USER, summary="cancelled")
        record_audit(s, action="conversation.message_posted", path=AuditPath.RESEARCH,
                     subject_type="conversation", subject_id=str(uuid.uuid4()),
                     user_id=user_id, actor_kind=ActorKind.USER, summary="asked: other",
                     details={"agent_run_id": str(uuid.uuid4())})
        await s.commit()
        ids = {asked.id, decided.id, cancelled.id}
        asked_id = asked.id
    async with make_client(invitee) as client:
        about = (await client.get(EVENTS, params={"agent_run_id": run_id})).json()
        detail = (await client.get(f"{EVENTS}/{asked_id}")).json()
    async with make_client(another_invitee) as theirs:
        hidden = (await theirs.get(EVENTS, params={"agent_run_id": run_id})).json()

    assert {e["id"] for e in about["events"]} == ids
    assert hidden["events"] == []
    (approval,) = detail["agent_run"]["approvals"]
    assert approval["approval_id"] == approval_id
    assert approval["status"] == "approved"
    assert approval["decided_by_email"] == invitee[0]
    assert approval["decided_at"] is not None


# -- the backfill ------------------------------------------------------------------


async def test_the_backfill_copies_history_once(make_client, invitee, session_factory) -> None:
    from fdi.modules.agents.models import ConversationRow
    from fdi.modules.audit.repositories.log import backfill_audit_events, backfill_id
    from fdi.modules.companies.models import Company, CompanyChange

    user_id = await _user_id(session_factory, invitee)
    company_id, change_id, conversation_id = (str(uuid.uuid4()) for _ in range(3))
    async with session_factory() as s:
        s.add(Company(id=company_id, cin=_cin(), name="Historic Ltd"))
        await s.flush()
        s.add(CompanyChange(id=change_id, company_id=company_id, invitee_id=user_id,
                            action="create", detail={"name": "Historic Ltd"}))
        s.add(ConversationRow(id=conversation_id, user_id=user_id, title="Old chat",
                              company_id=company_id))
        await s.commit()
    before = datetime.now(UTC) + timedelta(minutes=1)

    first, _ = await backfill_audit_events(session_factory, before=before)
    second, _ = await backfill_audit_events(session_factory, before=before)

    assert first.inserted["company_change"] >= 1
    assert first.inserted["conversation"] >= 1
    assert sum(second.inserted.values()) == 0
    (copied,) = await _rows(session_factory, source_table="company_change",
                            source_id=change_id)
    assert copied.id == backfill_id("company_change", change_id)
    assert (copied.action, copied.path, copied.subject_id, copied.user_id) == (
        "company.created", "filings", company_id, user_id)
    assert copied.summary == "created Company Historic Ltd"
    (conv,) = await _rows(session_factory, source_table="conversation",
                          source_id=conversation_id)
    assert conv.action == "conversation.created"
    async with make_client(invitee) as client:
        listed = (await client.get(EVENTS, params={"company_id": company_id})).json()
    assert {e["source_table"] for e in listed["events"]} == {"company_change", "conversation"}


async def test_the_backfill_stops_at_the_first_live_event(session_factory) -> None:
    from fdi.modules.audit.repositories.events import AuditEventRepository
    from fdi.modules.audit.repositories.log import backfill_audit_events

    async with session_factory() as s:
        first_live = await AuditEventRepository(s).first_live_event_at()
    _, before = await backfill_audit_events(session_factory)
    if first_live is not None:
        assert before == first_live


async def test_admin_cli_grants_and_revokes(invitee, session_factory, monkeypatch,
                                            postgres_url) -> None:
    from fdi.core.config import get_settings
    from fdi.modules.identity import cli as admin_cli
    from tests.integration.conftest import _SETTINGS_STUBS

    monkeypatch.setenv("FDI_DATABASE_URL", postgres_url)
    for key, value in _SETTINGS_STUBS.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()
    await admin_cli.amain(["grant-admin", "--email", invitee[0]])
    async with session_factory() as s:
        user = await UserRepository(s).get_by_email(invitee[0])
        assert user is not None and user.is_admin
    await admin_cli.amain(["revoke-admin", "--email", invitee[0]])
    async with session_factory() as s:
        user = await UserRepository(s).get_by_email(invitee[0])
        assert user is not None and not user.is_admin
