"""Extraction runs from the schema screen (#87, ADR-0023), end to end: draft
runs (dry runs that are never authoritative), runs filtered by schema and
version with summary counts, comparing two runs, and exporting one.

Same harness as test_extractions_api.py: the worker is played eagerly
against the fake model the routes were served."""

import csv
import io
import zipfile

import pytest
from sqlalchemy import select, text

from tests.integration.extraction import test_extractions_api as base
from tests.integration.extraction.test_extractions_api import (
    GROUPS,
    RUNS,
    SCHEMAS,
    TOTALS,
    _publish,
    _run,
    _work,
)
from tests.integration.extraction_support import AnsweringClient

pytestmark = pytest.mark.integration

# The S3 suite's fixtures: the app, the shared fake retrieval, three Reports.
api = base.api
fakes = base.fakes
reports = base.reports


async def _edit_draft(client, schema_id: str, change) -> dict:
    """Read the draft, let `change(fields)` edit its Fields, save it."""
    draft = (await client.get(f"{SCHEMAS}/{schema_id}/draft")).json()
    fields = change([dict(f) for f in draft["fields"]])
    put = await client.put(f"{SCHEMAS}/{schema_id}/draft", json={
        "revision": draft["revision"], "fields": fields, "groups": draft["groups"],
    })
    assert put.status_code == 200, put.text
    return put.json()


def _by_tag(table: dict) -> dict[str, dict]:
    tags = {c["field_id"]: c["tag"] for c in table["columns"]}
    return {tags[v["field_id"]]: v for v in table["rows"][0]["values"]}


def _reword_rev(fields: list[dict]) -> list[dict]:
    for f in fields:
        if f["tag"] == "REV":
            f["instructions"] = "Revenue from operations, net of GST, as printed."
    return fields


async def test_a_draft_run_is_a_dry_run_that_is_never_authoritative(
    api, invitee, reports, session_factory, store, fakes
) -> None:
    published_model = AnsweringClient({"REV": 100.0, "OI": 5.0, "AUD": "Deloitte"})
    draft_model = AnsweringClient({"REV": 120.0, "OI": 5.0, "AUD": "Deloitte"})
    async with api(invitee, published_model) as client:
        v1 = await _publish(client, "Dry runs", TOTALS, GROUPS)
        sid = v1["schema_id"]
        first = await _run(client, {"schema_id": sid, "report_ids": reports[:2]})
        await _work(session_factory, store, fakes, first, published_model)

        draft = await _edit_draft(client, sid, _reword_rev)
        plan = (await client.post(f"{RUNS}/plan", json={
            "schema_id": sid, "report_ids": reports[:2], "use_draft": True})).json()
        dry = await _run(client, {"schema_id": sid, "report_ids": reports[:2],
                                  "use_draft": True})
        await _work(session_factory, store, fakes, dry, draft_model)
        run = (await client.get(f"{RUNS}/{dry['run_id']}")).json()
        results = (await client.get(f"{RUNS}/{dry['run_id']}/results")).json()
        report_view = (await client.get(f"/api/v1/reports/{reports[0]}/extracted-values",
                                        params={"schema_id": sid})).json()
        rev_read = _by_tag(results)["REV"]["read_id"]
        review = await client.post(f"/api/v1/extracted-values/{rev_read}/review",
                                   json={"action": "accepted"})
        reused_review = await client.post(
            f"/api/v1/extracted-values/{_by_tag(results)['OI']['read_id']}/review",
            json={"action": "accepted"})

        # The draft moves on: the run still reads as the draft it ran.
        await _edit_draft(client, sid, lambda fs: [{**f, "name": f["name"] + " (v2)"}
                                                   for f in fs])
        results_later = (await client.get(f"{RUNS}/{dry['run_id']}/results")).json()

    assert plan["is_draft"] is True and plan["version"] is None
    assert {c["reason"] for c in plan["cells"] if c["action"] == "extract"} == {
        "definition_changed"}, "only the reworded Field is read again"
    assert run["is_draft"] is True and run["version"] is None
    assert run["draft_revision"] == draft["revision"] and run["draft_base_version"] == 1
    assert run["status"] == "succeeded"
    assert draft_model.fields_asked == ["REV", "REV"], "the rest is reused for free"
    assert results["is_draft"] is True and results["version"] is None
    assert _by_tag(results)["REV"]["value"] == 120.0
    assert _by_tag(results)["TI"]["value"] == 125.0, "derived from the draft's reads"

    shown = _by_tag(report_view)
    assert shown["REV"]["value"] == 100.0, "the Report view never shows a draft read"
    assert shown["REV"]["read_id"] != rev_read
    assert review.status_code == 409 and "draft run" in review.json()["detail"]
    assert reused_review.status_code == 200, "a reused published read is reviewable"

    assert [c["name"] for c in results_later["columns"]] == [
        c["name"] for c in results["columns"]], "the snapshot, not the live draft"
    assert all(not c["name"].endswith("(v2)") for c in results_later["columns"])

    async with session_factory() as s:
        events = (await s.execute(text(
            "SELECT action, details FROM audit_event WHERE subject_id = :r"),
            {"r": dry["run_id"]})).all()
    assert [(a, d["use_draft"]) for a, d in events] == [("extraction_run.started", True)]


async def test_publishing_and_rerunning_adopts_the_draft_reads_for_free(
    api, invitee, reports, session_factory, store, fakes
) -> None:
    from fdi.modules.extraction.models import ValueReview
    from fdi.modules.facts import FinancialFactService
    from fdi.modules.identity.models import AppUser

    first_model = AnsweringClient({"REV": 100.0})
    draft_model = AnsweringClient({"REV": 120.0})
    async with api(invitee, first_model) as client:
        v1 = await _publish(client, "Adopt", TOTALS, GROUPS)
        sid = v1["schema_id"]
        first = await _run(client, {"schema_id": sid, "report_ids": reports[:1]})
        await _work(session_factory, store, fakes, first, first_model)
        first_results = (await client.get(f"{RUNS}/{first['run_id']}/results")).json()
        draft = await _edit_draft(client, sid, _reword_rev)
        dry = await _run(client, {"schema_id": sid, "report_ids": reports[:1],
                                  "use_draft": True})
        await _work(session_factory, store, fakes, dry, draft_model)
        dry_rev = _by_tag((await client.get(f"{RUNS}/{dry['run_id']}/results")).json())["REV"]

        published_rev = _by_tag(first_results)["REV"]["read_id"]
        accepted = await client.post(f"/api/v1/extracted-values/{published_rev}/review",
                                     json={"action": "accepted"})
        # A (newer) review that slipped past the API onto the draft read must
        # not reach the Financial facts either.
        async with session_factory() as s:
            user_id = (await s.execute(select(AppUser.id).where(
                AppUser.email == invitee[0]))).scalar_one()
            s.add(ValueReview(id="draft-review-" + dry["run_id"][:20],
                              read_id=dry_rev["read_id"], action="corrected", value=999.0,
                              user_id=user_id))
            await s.commit()
        async with session_factory() as s:
            facts_before = await FinancialFactService(
                session=s, store=store)._extracted_values(reports[0])

        v2 = await client.post(f"{SCHEMAS}/{sid}/draft/publish",
                               json={"revision": draft["revision"], "notes": "reword REV"})
        assert v2.status_code == 201, v2.text
        # v2 reads REV exactly as the draft did, but no published run has
        # chosen that read yet: it is still a dry run's.
        before_rerun = (await client.get(f"/api/v1/reports/{reports[0]}/extracted-values",
                                         params={"schema_id": sid})).json()
        rerun_model = AnsweringClient({"REV": 555.0})
        again = await _run(client, {"schema_id": sid, "report_ids": reports[:1]})
        await _work(session_factory, store, fakes, again, rerun_model)
        rerun = (await client.get(f"{RUNS}/{again['run_id']}/results")).json()
        report_view = (await client.get(f"/api/v1/reports/{reports[0]}/extracted-values",
                                        params={"schema_id": sid})).json()

    assert accepted.status_code == 200
    revs = [v for v in facts_before if v.id in (dry_rev["read_id"], published_rev)]
    assert [(v.id, v.action) for v in revs] == [(published_rev, "accepted")], \
        "Financial facts read the published review, never the draft one"
    assert _by_tag(before_rerun)["REV"]["status"] == "not_extracted"
    assert rerun_model.calls == [], "the published re-run reuses the draft's reads"
    assert _by_tag(rerun)["REV"]["read_id"] == dry_rev["read_id"]
    assert _by_tag(report_view)["REV"]["read_id"] == dry_rev["read_id"], \
        "adopted by a published run: now authoritative"


async def test_draft_runs_are_refused_where_they_make_no_sense(
    api, invitee, another_invitee, reports, session_factory, store, fakes
) -> None:
    model = AnsweringClient()
    async with api(invitee, model) as client:
        v1 = await _publish(client, "Refusals", TOTALS, GROUPS)
        sid = v1["schema_id"]
        rev = next(f["field_id"] for f in v1["fields"] if f["tag"] == "REV")
        with_version = await client.post(RUNS, json={
            "schema_id": sid, "version": 1, "report_ids": reports[:1], "use_draft": True})
        forced = await client.post(RUNS, json={
            "schema_id": sid, "report_ids": reports[:1], "use_draft": True,
            "force_field_ids": [rev]})
        standard = next(s for s in (await client.get(SCHEMAS)).json()["schemas"]
                        if s["is_standard"])
        system = await client.post(RUNS, json={
            "schema_id": standard["id"], "report_ids": reports[:1], "use_draft": True})
    async with api(another_invitee, model) as other:
        not_owner = await other.post(RUNS, json={
            "schema_id": sid, "report_ids": reports[:1], "use_draft": True})

    assert with_version.status_code == 422
    assert forced.status_code == 422
    assert system.status_code == 422
    assert not_owner.status_code == 422 and "owner" in not_owner.json()["detail"]


async def test_runs_filter_by_schema_and_version_with_summary_counts(
    api, invitee, reports, session_factory, store, fakes
) -> None:
    model = AnsweringClient({"REV": 100.0, "OI": None, "AUD": "Deloitte"}, confidence=0.4)
    async with api(invitee, model) as client:
        v1 = await _publish(client, "Listed", TOTALS, GROUPS)
        sid = v1["schema_id"]
        other = await _publish(client, "Other", TOTALS, GROUPS)
        a = await _run(client, {"schema_id": sid, "report_ids": reports[:2]})
        await _work(session_factory, store, fakes, a, model)
        await _work(session_factory, store, fakes, await _run(
            client, {"schema_id": other["schema_id"], "report_ids": reports[:1]}), model)
        draft = await _edit_draft(client, sid, _reword_rev)
        d = await _run(client, {"schema_id": sid, "report_ids": reports[:1], "use_draft": True})
        all_of_schema = (await client.get(RUNS, params={"schema_id": sid})).json()["runs"]
        v1_only = (await client.get(RUNS, params={"schema_id": sid,
                                                  "schema_version": 1})).json()["runs"]
        drafts = (await client.get(RUNS, params={"schema_id": sid,
                                                 "use_draft": True})).json()["runs"]
        published = (await client.get(RUNS, params={"schema_id": sid,
                                                    "use_draft": False})).json()["runs"]
        summary = (await client.get(f"{SCHEMAS}/{sid}")).json()

    assert [r["id"] for r in all_of_schema] == [d["run_id"], a["run_id"]]
    assert [r["id"] for r in v1_only] == [a["run_id"]]
    assert [r["id"] for r in drafts] == [d["run_id"]]
    assert drafts[0]["draft_revision"] == draft["revision"]
    assert [r["id"] for r in published] == [a["run_id"]]
    done = next(r for r in all_of_schema if r["id"] == a["run_id"])
    # Two Reports x {REV, OI, AUD}: OI is not in the Report; everything read
    # is under the 0.6 threshold.
    assert done["summary"] == {"filled": 4, "missing": 2, "low_confidence": 4,
                               "reports": 2, "reports_done": 2}
    assert done["started_by_email"] == invitee[0]
    assert done["duration_seconds"] is not None and done["duration_seconds"] >= 0
    queued = next(r for r in all_of_schema if r["id"] == d["run_id"])
    assert queued["summary"]["reports_done"] == 0 and queued["status"] == "queued"
    assert summary["last_run_at"] is not None


async def test_compare_two_runs_field_by_field(
    api, invitee, reports, session_factory, store, fakes
) -> None:
    v1_model = AnsweringClient({"REV": 100.0, "OI": 5.0, "AUD": "Deloitte"})
    v2_model = AnsweringClient({"REV": 120.0, "OI": 5.0, "AUD": None, "CAPEX": 7.0})
    async with api(invitee, v1_model) as client:
        v1 = await _publish(client, "Compared", TOTALS, GROUPS)
        sid = v1["schema_id"]
        a = await _run(client, {"schema_id": sid, "report_ids": reports[:2]})
        await _work(session_factory, store, fakes, a, v1_model)

        def change(fields: list[dict]) -> list[dict]:
            out = _reword_rev(fields)
            for f in out:
                if f["tag"] == "AUD":
                    f["instructions"] = "The statutory auditor's firm name."
            # OI deleted and re-added under the same tag: a new Field id.
            oi = next(f for f in out if f["tag"] == "OI")
            out = [f for f in out if f["tag"] != "OI"]
            out.append({k: v for k, v in oi.items() if k != "field_id"})
            out.append({"name": "Capital expenditure", "tag": "CAPEX", "group": "pl"})
            return out

        await _edit_draft(client, sid, change)
        b = await _run(client, {"schema_id": sid, "report_ids": reports[1:3],
                                "use_draft": True})
        await _work(session_factory, store, fakes, b, v2_model)
        compared = await client.get(f"{RUNS}/compare",
                                    params={"run_a": a["run_id"], "run_b": b["run_id"]})
        same = await client.get(f"{RUNS}/compare",
                                params={"run_a": a["run_id"], "run_b": a["run_id"]})
        unknown = await client.get(f"{RUNS}/compare",
                                   params={"run_a": a["run_id"], "run_b": "nope"})

    assert compared.status_code == 200, compared.text
    body = compared.json()
    assert [r["doc_id"] for r in body["reports"]] == [reports[1]]
    assert body["reports_only_in_a"] == [reports[0]]
    assert body["reports_only_in_b"] == [reports[2]]
    assert body["run_a"]["id"] == a["run_id"] and body["run_b"]["is_draft"] is True
    fields = {f["tag"]: f for f in body["fields"]}
    assert fields["REV"]["matched_by"] == "field_id"
    assert fields["REV"]["cells"][0]["change"] == "changed"
    assert fields["REV"]["cells"][0]["a"]["value"] == 100.0
    assert fields["REV"]["cells"][0]["b"]["value"] == 120.0
    assert fields["OI"]["matched_by"] == "tag"
    assert fields["OI"]["field_id_a"] != fields["OI"]["field_id_b"]
    assert fields["OI"]["cells"][0]["change"] == "unchanged"
    assert fields["AUD"]["cells"][0]["change"] == "lost"
    assert fields["CAPEX"]["field_id_a"] is None
    assert fields["CAPEX"]["cells"][0]["change"] == "new"
    assert fields["TI"]["cells"][0]["change"] == "changed", "105 -> 125"
    assert body["totals"] == {"changed": 2, "new": 1, "lost": 1, "unchanged": 1}
    assert same.status_code == 422
    assert unknown.status_code == 404


async def test_export_csv_and_xlsx(
    api, invitee, reports, session_factory, store, fakes
) -> None:
    model = AnsweringClient({"REV": -12.5, "OI": 5.0, "AUD": "=HYPERLINK(\"http://x\")"})
    async with api(invitee, model) as client:
        v1 = await _publish(client, "Exported", TOTALS, GROUPS)
        accepted = await _run(client, {"schema_id": v1["schema_id"],
                                       "report_ids": reports[:1]})
        await _work(session_factory, store, fakes, accepted, model)
        as_csv = await client.get(f"{RUNS}/{accepted['run_id']}/export")
        as_xlsx = await client.get(f"{RUNS}/{accepted['run_id']}/export",
                                   params={"format": "xlsx"})
        bad = await client.get(f"{RUNS}/{accepted['run_id']}/export",
                               params={"format": "pdf"})
    async with api(invitee, model) as client:
        missing = await client.get(f"{RUNS}/00000000-0000-0000-0000-000000000000/export")

    assert as_csv.status_code == 200
    assert as_csv.headers["content-type"].startswith("text/csv")
    assert f'extraction-{accepted["run_id"]}.csv' in as_csv.headers["content-disposition"]
    header, row = list(csv.reader(io.StringIO(as_csv.text)))
    cells = dict(zip(header, row, strict=True))
    assert cells["Revenue [REV]"] == "-12.5", "a negative number is not a formula"
    assert cells["Auditor [AUD]"] == "'=HYPERLINK(\"http://x\")"
    assert cells["Total income [TI]"] == "-7.5"

    assert as_xlsx.status_code == 200
    assert as_xlsx.headers["content-type"].startswith(
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    with zipfile.ZipFile(io.BytesIO(as_xlsx.content)) as z:
        sheet = z.read("xl/worksheets/sheet1.xml").decode()
        strings = z.read("xl/sharedStrings.xml").decode()
    assert "<f>" not in sheet
    assert "'=HYPERLINK" in strings
    assert bad.status_code == 422
    assert missing.status_code == 404


async def test_a_draft_run_retries_its_own_snapshot(
    api, invitee, reports, session_factory, store, fakes
) -> None:
    flaky = AnsweringClient(fail=lambda paths: "AUD" in paths)
    async with api(invitee, flaky) as client:
        v1 = await _publish(client, "Draft retry", TOTALS, GROUPS)
        sid = v1["schema_id"]
        await _edit_draft(client, sid, _reword_rev)
        dry = await _run(client, {"schema_id": sid, "report_ids": reports[:1],
                                  "use_draft": True})
        await _work(session_factory, store, fakes, dry, flaky)
        await _edit_draft(client, sid, lambda fs: [f for f in fs if f["tag"] != "AUD"])
        retry = await client.post(f"{RUNS}/{dry['run_id']}/retry")
        healthy = AnsweringClient()
        await _work(session_factory, store, fakes, retry.json(), healthy)
        retried = (await client.get(f"{RUNS}/{retry.json()['run_id']}")).json()

    assert retry.status_code == 202
    assert healthy.calls == [["AUD"]], "the snapshot still has AUD"
    assert retried["is_draft"] is True and retried["retry_of"] == dry["run_id"]
    assert retried["status"] == "succeeded"


async def test_rejecting_a_value_leaves_no_value_and_is_audited(
    api, invitee, reports, session_factory, store, fakes
) -> None:
    model = AnsweringClient({"REV": 100.0, "OI": 5.0, "AUD": "Deloitte"})
    async with api(invitee, model) as client:
        v1 = await _publish(client, "Rejected", TOTALS, GROUPS)
        accepted = await _run(client, {"schema_id": v1["schema_id"],
                                       "report_ids": reports[:1]})
        await _work(session_factory, store, fakes, accepted, model)
        results = (await client.get(f"{RUNS}/{accepted['run_id']}/results")).json()
        oi = _by_tag(results)["OI"]
        rejected = await client.post(f"/api/v1/extracted-values/{oi['read_id']}/review",
                                     json={"action": "rejected", "note": "a note row"})
        after = (await client.get(f"{RUNS}/{accepted['run_id']}/results")).json()

    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["status"] == "rejected"
    assert rejected.json()["value"] is None and rejected.json()["value_as_read"] == 5.0
    assert _by_tag(after)["OI"]["status"] == "rejected"
    assert _by_tag(after)["TI"]["value"] is None, "a rejected input is missing, not zero"
    async with session_factory() as s:
        actions = (await s.execute(text(
            "SELECT action, details->>'review' FROM audit_event WHERE subject_id = :r"),
            {"r": oi["read_id"]})).all()
    assert [tuple(a) for a in actions] == [("extracted_value.reviewed", "rejected")]
