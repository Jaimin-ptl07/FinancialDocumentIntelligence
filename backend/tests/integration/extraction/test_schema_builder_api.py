"""The schema builder merge (UX5, #86): the FDI standard schema as a read-only
system schema with its versions, forks with lineage, change notes, draft
validation, restoring a version into the draft, discarding the draft, and
what the schema list tells the UI."""

import uuid

import pytest
from sqlalchemy import select

pytestmark = pytest.mark.integration

BASE = "/api/v1/extraction-schemas"
REVENUE = {"name": "Revenue", "data_type": "decimal", "tag": "REV", "statement": "profit_and_loss"}
CAPEX = {"name": "Capital expenditure", "data_type": "decimal", "tag": "CAPEX",
         "statement": "cash_flow"}


async def _standard(client) -> dict:
    schemas = (await client.get(BASE)).json()["schemas"]
    return next(s for s in schemas if s["is_standard"])


async def _publish(client, sid: str, note: str = "a change") -> dict:
    draft = (await client.get(f"{BASE}/{sid}/draft")).json()
    r = await client.post(f"{BASE}/{sid}/draft/publish",
                          json={"revision": draft["revision"], "notes": note})
    assert r.status_code == 201, r.text
    return r.json()


async def _own(client, *fields: dict, name: str = "Mine") -> str:
    sid = (await client.post(BASE, json={"name": f"{name} {uuid.uuid4().hex[:6]}"})).json()["id"]
    revision = 0
    for f in fields:
        r = await client.post(f"{BASE}/{sid}/draft/fields", json={"revision": revision, "field": f})
        assert r.status_code == 201, r.text
        revision = r.json()["revision"]
    return sid


async def test_fork_the_standard_schema_edit_two_fields_and_publish_v1_with_a_note(
    make_client, invitee, session_factory
) -> None:
    """The issue's acceptance path, end to end."""
    async with make_client(invitee) as client:
        standard = await _standard(client)
        forked = await client.post(f"{BASE}/{standard['id']}/fork", json={})
        fid = forked.json()["id"]
        draft = (await client.get(f"{BASE}/{fid}/draft")).json()
        first, second = draft["fields"][0], draft["fields"][1]
        r1 = await client.patch(f"{BASE}/{fid}/draft/fields/{first['field_id']}", json={
            "revision": draft["revision"], "changes": {"description": "Edited once"}})
        r2 = await client.patch(f"{BASE}/{fid}/draft/fields/{second['field_id']}", json={
            "revision": r1.json()["revision"], "changes": {"unit": "INR lakh"}})
        listed = next(s for s in (await client.get(BASE)).json()["schemas"] if s["id"] == fid)
        v1 = await client.post(f"{BASE}/{fid}/draft/publish", json={
            "revision": r2.json()["revision"], "notes": "Two fields reworded"})
        versions = (await client.get(f"{BASE}/{fid}/versions")).json()["versions"]
        after = (await client.get(f"{BASE}/{fid}")).json()

    assert forked.status_code == 201, forked.text
    body = forked.json()
    assert body["owner_kind"] == "me" and body["owned_by_me"] is True
    assert body["forked_from"] == {"schema_id": standard["id"], "name": "FDI standard",
                                   "version": standard["latest_version"]}
    assert body["latest_version"] is None
    assert body["name"] == "FDI standard (fork)"
    # The fork's draft is the standard's latest version, Field for Field.
    assert len(draft["fields"]) == standard["field_count"]
    assert draft["unpublished"] is True
    # The list counts what changed since the latest version -- none yet, so
    # every Field is "added" until the first publish.
    assert listed["draft"]["unpublished"] is True
    assert listed["draft"]["field_count"] == standard["field_count"]
    assert v1.status_code == 201, v1.text
    assert v1.json()["version"] == 1 and v1.json()["notes"] == "Two fields reworded"
    assert [(v["version"], v["notes"]) for v in versions] == [(1, "Two fields reworded")]
    assert versions[0]["published_by_email"] == invitee[0]
    assert after["latest_version"] == 1
    assert after["draft"] == {**after["draft"], "unpublished": False, "change_count": 0,
                              "base_version": 1}

    from fdi.modules.audit.models import AuditEventRow as AuditEvent

    async with session_factory() as s:
        (event,) = (await s.execute(select(AuditEvent).where(
            AuditEvent.subject_id == fid, AuditEvent.action == "schema.forked"))).scalars().all()
    assert event.details["copied_from"] == standard["id"]
    assert event.details["copied_version"] == standard["latest_version"]
    assert event.summary.startswith("forked FDI standard v")


async def test_the_system_schema_is_read_only_but_readable_and_forkable(
    make_client, invitee
) -> None:
    async with make_client(invitee) as client:
        standard = await _standard(client)
        sid = standard["id"]
        versions = (await client.get(f"{BASE}/{sid}/versions")).json()["versions"]
        publish = await client.post(f"{BASE}/{sid}/draft/publish",
                                    json={"revision": 0, "notes": "mine now"})
        restore = await client.post(f"{BASE}/{sid}/versions/1/restore", json={"revision": 0})
        discard = await client.post(f"{BASE}/{sid}/draft/discard", json={"revision": 0})
        put = await client.put(f"{BASE}/{sid}/draft", json={"revision": 0, "fields": []})
        validate = await client.post(f"{BASE}/{sid}/draft/validate", json={})
    assert standard["owner_kind"] == "fdi" and standard["owner_user_id"] is None
    assert standard["forked_from"] is None
    assert standard["draft"]["unpublished"] is False
    assert versions and versions[-1]["version"] == 1
    for refused in (publish, restore, discard, put):
        assert refused.status_code == 403, refused.text
        assert "system schema and read-only; fork it" in refused.json()["detail"]
    assert validate.status_code == 200
    assert validate.json()["valid"] is True


async def test_fork_a_named_version_and_unknown_ones(make_client, invitee) -> None:
    async with make_client(invitee) as client:
        sid = await _own(client, REVENUE)
        await _publish(client, sid, "v1")
        draft = (await client.get(f"{BASE}/{sid}/draft")).json()
        await client.post(f"{BASE}/{sid}/draft/fields",
                          json={"revision": draft["revision"], "field": CAPEX})
        await _publish(client, sid, "v2")
        fork_v1 = await client.post(f"{BASE}/{sid}/fork", json={"version": 1, "name": "Old"})
        v1_draft = (await client.get(f"{BASE}/{fork_v1.json()['id']}/draft")).json()
        missing = await client.post(f"{BASE}/{sid}/fork", json={"version": 9})
        unpublished = await _own(client, REVENUE)
        nothing = await client.post(f"{BASE}/{unpublished}/fork", json={})
    assert fork_v1.status_code == 201
    assert fork_v1.json()["name"] == "Old"
    assert fork_v1.json()["forked_from"]["version"] == 1
    assert [f["tag"] for f in v1_draft["fields"]] == ["REV"]
    assert missing.status_code == 404
    assert nothing.status_code == 404, "nothing published to fork"


async def test_publishing_needs_a_change_note(make_client, invitee) -> None:
    async with make_client(invitee) as client:
        sid = await _own(client, REVENUE)
        draft = (await client.get(f"{BASE}/{sid}/draft")).json()
        missing = await client.post(f"{BASE}/{sid}/draft/publish",
                                    json={"revision": draft["revision"]})
        blank = await client.post(f"{BASE}/{sid}/draft/publish",
                                  json={"revision": draft["revision"], "notes": "   "})
        ok = await client.post(f"{BASE}/{sid}/draft/publish",
                               json={"revision": draft["revision"], "notes": "  First cut  "})
    assert missing.status_code == 422
    assert blank.status_code == 422
    assert "notes" in blank.text or "change note" in blank.text
    assert ok.status_code == 201 and ok.json()["notes"] == "First cut"


async def test_restore_an_old_version_into_the_draft(make_client, invitee) -> None:
    async with make_client(invitee) as client:
        sid = await _own(client, REVENUE)
        await _publish(client, sid, "v1")
        draft = (await client.get(f"{BASE}/{sid}/draft")).json()
        await client.post(f"{BASE}/{sid}/draft/fields",
                          json={"revision": draft["revision"], "field": CAPEX})
        await _publish(client, sid, "adds capex")
        before = (await client.get(f"{BASE}/{sid}/draft")).json()
        stale = await client.post(f"{BASE}/{sid}/versions/1/restore",
                                  json={"revision": before["revision"] - 1})
        restored = await client.post(f"{BASE}/{sid}/versions/1/restore",
                                     json={"revision": before["revision"]})
        listed = (await client.get(f"{BASE}/{sid}")).json()
        v2 = await _publish(client, sid, "back to v1")
        missing = await client.post(f"{BASE}/{sid}/versions/42/restore",
                                    json={"revision": 0})
    assert stale.status_code == 409
    assert restored.status_code == 200, restored.text
    body = restored.json()
    assert body["revision"] == before["revision"] + 1
    assert body["unpublished"] is True
    assert [f["tag"] for f in body["fields"]] == ["REV"]
    assert [f["tag"] for f in body["changes"]["removed"]] == ["CAPEX"]
    assert listed["draft"] == {**listed["draft"], "unpublished": True, "change_count": 1,
                               "removed": 1, "base_version": 2}
    assert v2["version"] == 3 and [f["tag"] for f in v2["fields"]] == ["REV"]
    assert missing.status_code == 404


async def test_discard_the_draft(make_client, invitee) -> None:
    async with make_client(invitee) as client:
        never = await _own(client, REVENUE)
        d0 = (await client.get(f"{BASE}/{never}/draft")).json()
        emptied = await client.post(f"{BASE}/{never}/draft/discard",
                                    json={"revision": d0["revision"]})
        sid = await _own(client, REVENUE)
        await _publish(client, sid)
        draft = (await client.get(f"{BASE}/{sid}/draft")).json()
        edited = await client.post(f"{BASE}/{sid}/draft/fields",
                                   json={"revision": draft["revision"], "field": CAPEX})
        discarded = await client.post(f"{BASE}/{sid}/draft/discard",
                                      json={"revision": edited.json()["revision"]})
    assert emptied.status_code == 200 and emptied.json()["fields"] == []
    assert discarded.status_code == 200
    assert discarded.json()["unpublished"] is False
    assert [f["tag"] for f in discarded.json()["fields"]] == ["REV"]


async def test_validate_the_stored_draft_or_the_fields_about_to_be_saved(
    make_client, invitee
) -> None:
    async with make_client(invitee) as client:
        sid = await _own(client, REVENUE)
        stored = await client.post(f"{BASE}/{sid}/draft/validate", json={})
        draft = (await client.get(f"{BASE}/{sid}/draft")).json()
        rev_id = draft["fields"][0]["field_id"]
        submitted = await client.post(f"{BASE}/{sid}/draft/validate", json={
            "fields": [
                draft["fields"][0],
                {"field_id": str(uuid.uuid4()), "name": "Dup", "tag": "REV"},
                {"field_id": "bad-1", "name": "", "data_type": "money"},
                {"name": "Net", "tag": "NET", "origin": "derived",
                 "derivation": {"inputs": ["MISSING"]}},
                {"name": "Auditor", "data_type": "string", "validation": {"min": 0}},
            ],
            "groups": [{"key": "idle", "retrieval_query": "nothing"}],
        })
        unchanged = (await client.get(f"{BASE}/{sid}/draft")).json()
    assert stored.status_code == 200
    assert stored.json() == {"valid": True, "errors": [], "warnings": [], "field_count": 1,
                             "group_count": 0}
    report = submitted.json()
    assert report["valid"] is False
    assert report["field_count"] == 5 and report["group_count"] == 1
    errors = {(e["field_id"], e["message"]) for e in report["errors"]}
    assert any(fid == "bad-1" and '"name"' in m for fid, m in errors)
    assert any(fid == "bad-1" and '"data_type"' in m for fid, m in errors)
    assert any("tag 'REV' appears twice" in m for _f, m in errors)
    assert any("'MISSING'" in m for _f, m in errors)
    warnings = " | ".join(w["message"] for w in report["warnings"])
    assert "group 'idle' has no Fields" in warnings
    assert "['min'] never apply" in warnings
    # A dry run: the draft is exactly as it was.
    assert unchanged["revision"] == draft["revision"]
    assert [f["field_id"] for f in unchanged["fields"]] == [rev_id]


async def test_the_list_says_owner_draft_status_and_lineage(
    make_client, invitee, another_invitee
) -> None:
    async with make_client(invitee) as owner:
        sid = await _own(owner, REVENUE, name="Owned")
        await _publish(owner, sid)
        draft = (await owner.get(f"{BASE}/{sid}/draft")).json()
        await owner.post(f"{BASE}/{sid}/draft/fields",
                         json={"revision": draft["revision"], "field": CAPEX})
        mine = next(s for s in (await owner.get(BASE)).json()["schemas"] if s["id"] == sid)
    async with make_client(another_invitee) as other:
        theirs = next(s for s in (await other.get(BASE)).json()["schemas"] if s["id"] == sid)
        fork = (await other.post(BASE, json={"name": "Copy", "copy_from": {"schema_id": sid}}))
    assert mine["owner_kind"] == "me" and mine["owner_email"] == invitee[0]
    assert mine["latest_version"] == 1 and mine["field_count"] == 1
    assert mine["draft"] == {"revision": draft["revision"] + 1, "base_version": 1,
                             "field_count": 2, "unpublished": True, "change_count": 1,
                             "added": 1, "removed": 0, "changed": 0}
    assert mine["last_run_at"] is None
    assert theirs["owner_kind"] == "other" and theirs["owned_by_me"] is False
    # A copy through POST /extraction-schemas records lineage too.
    assert fork.json()["forked_from"]["schema_id"] == sid
    assert fork.json()["forked_from"]["version"] == 1
