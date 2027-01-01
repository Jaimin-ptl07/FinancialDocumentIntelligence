"""`/api/v1/extractions` and Extracted values (S3), end to end.

The worker is played eagerly (`execute_job`, as test_api.py's `run_job`)
against the same fake model the routes were served, so every assertion about
"which Fields reached the model" is about the real queued path: route ->
api_job -> execute_job -> execute_run -> engine."""

from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from fdi.core.config import get_settings
from fdi.modules.retrieval.ports.embeddings import FakeEmbeddingClient
from fdi.modules.retrieval.ports.vector import FakeVectorStore
from tests.conftest import TEST_SIGNING_SECRET
from tests.integration.conftest import authenticate, job_services
from tests.integration.extraction_support import AnsweringClient, indexed_report

pytestmark = pytest.mark.integration

SCORE_PIPELINE = Path(__file__).resolve().parents[4] / "scripts" / "score_pipeline.py"
SCHEMAS = "/api/v1/extraction-schemas"
RUNS = "/api/v1/extractions"


@pytest.fixture
def fakes() -> tuple[FakeEmbeddingClient, FakeVectorStore]:
    return FakeEmbeddingClient(dim=8), FakeVectorStore()


@pytest.fixture
async def api(postgres_url, minio_endpoint, amqp_url, redis_url, monkeypatch, fakes):
    """`api(creds, extractor)` -> a logged-in client whose app is served
    `extractor` (None: unconfigured) and the shared fake retrieval."""
    embedder, vector_store = fakes

    @asynccontextmanager
    async def _make(creds, extractor):
        for key, value in {
            "FDI_DATABASE_URL": postgres_url, "FDI_BROKER_URL": amqp_url,
            "FDI_RESULT_BACKEND": redis_url, "FDI_S3_ENDPOINT": minio_endpoint,
            "FDI_S3_ACCESS_KEY": "minioadmin", "FDI_S3_SECRET_KEY": "minioadmin",
            "FDI_S3_BUCKET": "test-artifacts", "FDI_AUTH_SECRET": TEST_SIGNING_SECRET,
        }.items():
            monkeypatch.setenv(key, value)
        get_settings.cache_clear()
        from fdi.main import create_app
        from fdi.modules.extraction.dependencies import get_extractor_client
        from fdi.modules.llmops.dependencies import get_llm_registry
        from fdi.modules.retrieval.dependencies import get_embedder, get_vector_store

        app = create_app()
        app.dependency_overrides[get_extractor_client] = lambda: extractor
        # The worker is played without a registry (`_work`), so the routes
        # judge reads without one too: the client's own model, the code prompt.
        # test_extraction_registry_api.py plays both sides with the registry.
        app.dependency_overrides[get_llm_registry] = lambda: None
        app.dependency_overrides[get_embedder] = lambda: embedder
        app.dependency_overrides[get_vector_store] = lambda: vector_store
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            await authenticate(client, creds)
            yield client

    return _make


@pytest.fixture
async def reports(session_factory, store, fakes) -> list[str]:
    embedder, vector_store = fakes
    return [await indexed_report(session_factory, store, embedder=embedder,
                                 vector_store=vector_store) for _ in range(3)]


async def _work(session_factory, store, fakes, accepted, extractor) -> None:
    """Play the worker for one queued run."""
    from fdi.modules.jobs import execute_job

    embedder, vector_store = fakes
    await execute_job(accepted["job_id"], job_services(
        session_factory, store, extractor_client=extractor, embedder=embedder,
        vector_store=vector_store,
    ))


async def _publish(client, name: str, fields: list[dict], groups: list[dict] | None = None,
                   copy_from: str | None = None) -> dict:
    body: dict = {"name": name}
    if copy_from:
        body["copy_from"] = {"schema_id": copy_from}
    schema = (await client.post(SCHEMAS, json=body)).json()
    draft = (await client.get(f"{SCHEMAS}/{schema['id']}/draft")).json()
    if fields or groups:
        put = await client.put(f"{SCHEMAS}/{schema['id']}/draft", json={
            "revision": draft["revision"], "fields": draft["fields"] + fields,
            "groups": draft["groups"] + (groups or []),
        })
        assert put.status_code == 200, put.text
        draft = put.json()
    v = await client.post(f"{SCHEMAS}/{schema['id']}/draft/publish",
                          json={"revision": draft["revision"], "notes": "a change"})
    assert v.status_code == 201, v.text
    return v.json()


TOTALS = [
    {"name": "Revenue", "tag": "REV", "group": "pl"},
    {"name": "Other income", "tag": "OI", "group": "pl"},
    {"name": "Total income", "tag": "TI", "origin": "derived",
     "derivation": {"inputs": ["REV", "OI"]}},
    {"name": "Auditor", "tag": "AUD", "data_type": "string", "group": "front"},
]
GROUPS = [
    {"key": "pl", "title": "Profit and Loss", "retrieval_query": "Revenue from operations"},
    {"key": "front", "title": "Front matter", "retrieval_query": "statutory auditors"},
]


async def _run(client, body: dict) -> dict:
    r = await client.post(RUNS, json=body)
    assert r.status_code == 202, r.text
    return r.json()


async def test_acceptance_adding_one_field_to_a_standard_copy_reads_only_it(
    api, invitee, reports, session_factory, store, fakes
) -> None:
    """Design §17.2: add one Field to a copy of the standard schema, extract
    it from three Reports of one Company -- the model is called only for it."""
    model = AnsweringClient()
    async with api(invitee, model) as client:
        standard = next(s for s in (await client.get(SCHEMAS)).json()["schemas"]
                        if s["is_standard"])
        first = await _run(client, {"schema_id": standard["id"], "report_ids": reports})
        await _work(session_factory, store, fakes, first, model)
        done = (await client.get(f"{RUNS}/{first['run_id']}")).json()
        standard_calls = len(model.calls)

        copy = await _publish(client, "Standard + capex", [{
            "name": "Capital expenditure", "tag": "CAPEXP", "group": "CF",
            "description": "Purchase of property, plant and equipment",
        }], copy_from=standard["id"])
        plan = (await client.post(f"{RUNS}/plan", json={
            "schema_id": copy["schema_id"], "report_ids": reports,
        })).json()
        model.calls.clear()
        second = await _run(client, {"schema_id": copy["schema_id"], "report_ids": reports})
        await _work(session_factory, store, fakes, second, model)
        run = (await client.get(f"{RUNS}/{second['run_id']}")).json()
        results = (await client.get(f"{RUNS}/{second['run_id']}/results")).json()

    assert done["status"] == "succeeded"
    # Five statement groups; Profit and Loss is over the per-call limit, so two calls (#184).
    assert standard_calls == 6 * 3, "one call per statement group per Report, two for P&L"
    assert plan["to_extract"] == 3
    assert {c["reason"] for c in plan["cells"] if c["action"] == "extract"} == {"missing"}
    assert model.calls == [["CAPEXP"]] * 3, "only the new Field reached the model"
    assert run["status"] == "succeeded"
    extracted = copy["field_count"] - sum(1 for f in copy["fields"]
                                          if f["origin"] == "derived")
    for report in run["reports"]:
        assert report["counts"]["reused"] == extracted - 1
        assert report["counts"]["extracted"] == 1
    capex = next(c for c in results["columns"] if c["tag"] == "CAPEXP")
    for row in results["rows"]:
        cell = next(v for v in row["values"] if v["field_id"] == capex["field_id"])
        assert cell["value"] == 1.0 and cell["read_id"]


async def test_results_review_and_derived_totals(
    api, invitee, reports, session_factory, store, fakes
) -> None:
    model = AnsweringClient({"REV": 100.0, "OI": 5.0, "AUD": "Deloitte"})
    async with api(invitee, model) as client:
        version = await _publish(client, "Totals", TOTALS, GROUPS)
        accepted = await _run(client, {"schema_id": version["schema_id"],
                                       "report_ids": reports[:1]})
        await _work(session_factory, store, fakes, accepted, model)
        table = (await client.get(f"{RUNS}/{accepted['run_id']}/results")).json()
        csv = await client.get(f"{RUNS}/{accepted['run_id']}/results?format=csv")

        by_tag = {c["tag"]: c["field_id"] for c in table["columns"]}
        cells = {v["field_id"]: v for v in table["rows"][0]["values"]}
        oi = cells[by_tag["OI"]]
        corrected = await client.post(f"/api/v1/extracted-values/{oi['read_id']}/review",
                                      json={"action": "corrected", "value": 7.0,
                                            "note": "note 21 restates it"})
        bad = await client.post(f"/api/v1/extracted-values/{oi['read_id']}/review",
                                json={"action": "corrected", "value": "seven"})
        accepted_aud = await client.post(
            f"/api/v1/extracted-values/{cells[by_tag['AUD']]['read_id']}/review",
            json={"action": "accepted"},
        )
        report_view = (await client.get(
            f"/api/v1/reports/{reports[0]}/extracted-values",
            params={"schema_id": version["schema_id"]},
        )).json()
        history = (await client.get(
            f"/api/v1/extracted-values/{oi['read_id']}/reviews"
        )).json()

    assert len(model.calls) == 2, "one call per retrieval group; the total is computed"
    assert cells[by_tag["TI"]]["status"] == "derived"
    assert cells[by_tag["TI"]]["value"] == 105.0
    assert cells[by_tag["TI"]]["derived_from"] == ["REV", "OI"]
    assert cells[by_tag["REV"]]["status"] == "extracted"
    assert cells[by_tag["REV"]]["basis"] in ("standalone", "consolidated")
    assert cells[by_tag["REV"]]["provenance"]["page"] == 1
    assert csv.status_code == 200 and csv.headers["content-type"].startswith("text/csv")
    header, row = csv.text.strip().splitlines()
    assert "Total income [TI]" in header and "105.0" in row

    assert corrected.status_code == 200
    assert corrected.json()["status"] == "corrected"
    assert corrected.json()["value"] == 7.0
    assert corrected.json()["value_as_read"] == 5.0, "the value as read is kept"
    assert bad.status_code == 422
    assert accepted_aud.json()["status"] == "accepted"
    after = {v["field_id"]: v for v in report_view["rows"][0]["values"]}
    assert after[by_tag["TI"]]["value"] == 107.0, "a correction carries into the total"
    assert after[by_tag["OI"]]["review"]["note"] == "note 21 restates it"
    assert [h["action"] for h in history["reviews"]] == ["corrected"]


async def test_a_partly_failed_run_is_retried_for_its_failures_only(
    api, invitee, reports, session_factory, store, fakes
) -> None:
    flaky = AnsweringClient(fail=lambda paths: "AUD" in paths)
    async with api(invitee, flaky) as client:
        version = await _publish(client, "Flaky", TOTALS, GROUPS)
        first = await _run(client, {"schema_id": version["schema_id"],
                                    "report_ids": reports[:2]})
        await _work(session_factory, store, fakes, first, flaky)
        failed_run = (await client.get(f"{RUNS}/{first['run_id']}")).json()
        retry = await client.post(f"{RUNS}/{first['run_id']}/retry")
        healthy = AnsweringClient()
        await _work(session_factory, store, fakes, retry.json(), healthy)
        retried = (await client.get(f"{RUNS}/{retry.json()['run_id']}")).json()
        nothing = await client.post(f"{RUNS}/{retry.json()['run_id']}/retry")

    assert failed_run["status"] == "partial"
    assert failed_run["counts"]["failed"] == 2
    assert all(r["status"] == "partial" for r in failed_run["reports"])
    assert retry.status_code == 202
    assert healthy.calls == [["AUD"], ["AUD"]], "only the failed Field, per Report"
    assert retried["status"] == "succeeded" and retried["retry_of"] == first["run_id"]
    assert nothing.status_code == 409


async def test_a_redelivered_run_pays_nothing_twice(
    api, invitee, reports, session_factory, store, fakes
) -> None:
    from sqlalchemy import update

    from fdi.modules.extraction.models import ExtractionRun, ExtractionRunReport
    from fdi.modules.extraction.services.execution import execute_run
    from fdi.modules.extraction.services.views import EngineDeps

    model = AnsweringClient()
    async with api(invitee, model) as client:
        version = await _publish(client, "Redelivery", TOTALS, GROUPS)
        accepted = await _run(client, {"schema_id": version["schema_id"],
                                       "report_ids": reports[:2],
                                       "force_field_ids": []})
        await _work(session_factory, store, fakes, accepted, model)
        calls = len(model.calls)
        # The worker "died" after reading but before recording the end: the
        # message is redelivered with the run still running.
        async with session_factory() as s:
            await s.execute(update(ExtractionRun).where(
                ExtractionRun.id == accepted["run_id"]).values(status="running"))
            await s.execute(update(ExtractionRunReport).where(
                ExtractionRunReport.run_id == accepted["run_id"]).values(status="running"))
            await s.commit()
        embedder, vector_store = fakes
        summary = await execute_run(accepted["run_id"], session_factory=session_factory,
                                    deps=EngineDeps(store=store, embedder=embedder,
                                                    vector_store=vector_store, client=model))
        run = (await client.get(f"{RUNS}/{accepted['run_id']}")).json()

    assert len(model.calls) == calls, "the redelivery reused every read"
    assert summary["status"] == "succeeded"
    for report in run["reports"]:
        assert report["counts"].get("extracted") == 3, "still this run's own reads"
        assert "reused" not in report["counts"]


async def test_a_worker_that_lost_its_lease_stops_and_the_next_one_pays_only_the_rest(
    api, invitee, reports, session_factory, store, fakes
) -> None:
    """#184: more calls per job must not mean paying for them twice."""
    from fdi.modules.extraction.domain.batches import CallLimits
    from fdi.modules.extraction.services.execution import execute_run
    from fdi.modules.extraction.services.views import EngineDeps
    from fdi.modules.jobs import LeaseLost

    model = AnsweringClient()
    model.call_limits = CallLimits(max_fields_per_call=1)  # type: ignore[attr-defined]
    embedder, vector_store = fakes

    def still_ours() -> None:
        if model.calls:
            raise LeaseLost("taken over")

    async with api(invitee, model) as client:
        version = await _publish(client, "Lost lease", TOTALS, GROUPS)
        accepted = await _run(client, {"schema_id": version["schema_id"],
                                       "report_ids": reports[:1]})
        deps = EngineDeps(store=store, embedder=embedder, vector_store=vector_store,
                          client=model, still_ours=still_ours)
        with pytest.raises(LeaseLost):
            await execute_run(accepted["run_id"], session_factory=session_factory, deps=deps)
        lost = (await client.get(f"{RUNS}/{accepted['run_id']}")).json()
        await _work(session_factory, store, fakes, accepted, model)
        done = (await client.get(f"{RUNS}/{accepted['run_id']}")).json()

    assert lost["status"] == "running", "the lost worker records no outcome"
    assert sorted(p for call in model.calls for p in call) == ["AUD", "OI", "REV"]
    assert done["status"] == "succeeded" and done["counts"]["extracted"] == 3


async def test_a_plan_counts_split_groups_and_possible_follow_ups(
    api, invitee, reports, session_factory, store, fakes
) -> None:
    from fdi.modules.extraction.domain.batches import CallLimits

    model = AnsweringClient()
    async with api(invitee, model) as client:
        version = await _publish(client, "Plan calls", TOTALS, GROUPS)
        body = {"schema_id": version["schema_id"], "report_ids": reports[:2]}
        whole = (await client.post(f"{RUNS}/plan", json=body)).json()
        model.call_limits = CallLimits(1, 1)  # type: ignore[attr-defined]
        split = (await client.post(f"{RUNS}/plan", json=body)).json()
        await _work(session_factory, store, fakes, await _run(client, body), model)
        after = (await client.post(f"{RUNS}/plan", json=body)).json()
    assert (whole["model_calls"], whole["max_model_calls"]) == (4, 12)
    assert (split["model_calls"], split["max_model_calls"]) == (6, 12)
    assert len(model.calls) == split["model_calls"]
    assert (after["model_calls"], after["max_model_calls"]) == (0, 0)


async def test_a_value_its_quoted_text_contradicts_needs_review(
    api, invitee, reports, session_factory, store, fakes
) -> None:
    # #190: the figure is kept as read, and correcting it settles it.
    model = AnsweringClient(
        {"REV": 84707, "OI": 5.0},
        snippets={"REV": "Total Comprehensive Income for the Year | 84,207 | 78,873 |"})
    async with api(invitee, model) as client:
        version = await _publish(client, "Misread", TOTALS, GROUPS)
        by_tag = {f["tag"]: f["field_id"] for f in version["fields"]}
        run = await _run(client, {"schema_id": version["schema_id"],
                                  "report_ids": reports[:1]})
        await _work(session_factory, store, fakes, run, model)
        results = (await client.get(f"{RUNS}/{run['run_id']}/results")).json()
        cells = {v["field_id"]: v for v in results["rows"][0]["values"]}
        rev = cells[by_tag["REV"]]
        corrected = (await client.post(f"/api/v1/extracted-values/{rev['read_id']}/review",
                                       json={"action": "corrected", "value": 84207})).json()
    assert (rev["status"], rev["value"], rev["value_as_read"]) == ("needs_review", 84707, 84707)
    assert "84,207" in rev["problems"][0]
    assert cells[by_tag["OI"]]["status"] == "extracted"
    assert (corrected["status"], corrected["value"]) == ("corrected", 84207)


async def test_a_cut_off_figure_is_stored_whole_beside_the_model_s_number(
    api, invitee, reports, session_factory, store, fakes
) -> None:
    # ADR-0030: put back on every read made (a first one and a forced one),
    # and never by reading again: the second run reuses the stored reads.
    snippets = {"REV": "| Revenue | 99,883 | 88,777 |", "OI": "| Other income | 1,238 | 1,015 |"}
    model = AnsweringClient({"REV": 99, "OI": 1}, snippets=snippets)
    async with api(invitee, model) as client:
        version = await _publish(client, "Cut off", TOTALS, GROUPS)
        by_tag = {f["tag"]: f["field_id"] for f in version["fields"]}
        body = {"schema_id": version["schema_id"], "report_ids": reports[:1]}

        async def read(**extra: object) -> dict[str, dict[str, object]]:
            run = await _run(client, {**body, **extra})
            await _work(session_factory, store, fakes, run, model)
            results = (await client.get(f"{RUNS}/{run['run_id']}/results")).json()
            return {v["field_id"]: v for v in results["rows"][0]["values"]}

        first = await read()
        calls = len(model.calls)
        again = await read()
        assert len(model.calls) == calls
        forced = await read(force_field_ids=[by_tag["REV"]])
    rev, oi = first[by_tag["REV"]], first[by_tag["OI"]]
    assert (rev["status"], rev["value"], rev["value_as_read"]) == ("extracted", 99883, 99883)
    assert rev["provenance"]["model_value"] == 99
    # two printed figures could be meant: left as read, and flagged
    assert (oi["status"], oi["value"]) == ("needs_review", 1)
    assert "model_value" not in oi["provenance"]
    assert again[by_tag["REV"]]["read_id"] == rev["read_id"]
    reread = forced[by_tag["REV"]]
    assert reread["read_id"] != rev["read_id"]
    assert (reread["value"], reread["provenance"]["model_value"]) == (99883, 99)


async def test_a_failed_forced_read_keeps_the_value_and_its_retry_forces_again(
    api, invitee, reports, session_factory, store, fakes
) -> None:
    good = AnsweringClient({"REV": 230974.0})
    async with api(invitee, good) as client:
        version = await _publish(client, "Forced failure", TOTALS, GROUPS)
        rev = next(f["field_id"] for f in version["fields"] if f["tag"] == "REV")
        body = {"schema_id": version["schema_id"], "report_ids": reports[:1]}
        await _work(session_factory, store, fakes, await _run(client, body), good)
        broken = AnsweringClient(fail=lambda paths: True)
        forced = await _run(client, {**body, "force_field_ids": [rev]})
        await _work(session_factory, store, fakes, forced, broken)
        run = (await client.get(f"{RUNS}/{forced['run_id']}")).json()
        shown = (await client.get(
            f"/api/v1/reports/{reports[0]}/extracted-values",
            params={"schema_id": version["schema_id"]})).json()
        retry = await client.post(f"{RUNS}/{forced['run_id']}/retry")
        healed = AnsweringClient({"REV": 5.0})
        await _work(session_factory, store, fakes, retry.json(), healed)
    assert run["status"] == "partial" and run["counts"]["failed"] == 1
    value = next(v for v in shown["rows"][0]["values"] if v["field_id"] == rev)
    assert value["value"] == 230974.0 and value["status"] == "extracted"
    assert healed.calls == [["REV"]]


async def test_forcing_a_field_rereads_it(
    api, invitee, reports, session_factory, store, fakes
) -> None:
    model = AnsweringClient()
    async with api(invitee, model) as client:
        version = await _publish(client, "Force", TOTALS, GROUPS)
        rev = next(f["field_id"] for f in version["fields"] if f["tag"] == "REV")
        body = {"schema_id": version["schema_id"], "report_ids": reports[:1]}
        await _work(session_factory, store, fakes, await _run(client, body), model)
        model.calls.clear()
        await _work(session_factory, store, fakes,
                    await _run(client, {**body, "force_field_ids": [rev]}), model)
    assert model.calls == [["REV"]]


async def test_runs_are_private_and_requests_are_checked(
    api, invitee, another_invitee, reports, session_factory, store, fakes
) -> None:
    from fdi.modules.documents import intake_document

    unindexed = await intake_document(
        pdf=b"%PDF-1.7\n%unindexed\n" + reports[0].encode(), filename="u.pdf",
        doc_key="unindexed", content_type="application/pdf",
        session_factory=session_factory, store=store,
    )
    model = AnsweringClient()
    async with api(invitee, model) as client:
        version = await _publish(client, "Mine", TOTALS, GROUPS)
        sid = version["schema_id"]
        accepted = await _run(client, {"schema_id": sid, "report_ids": reports[:1]})
        unknown_field = await client.post(RUNS, json={
            "schema_id": sid, "report_ids": reports[:1], "field_ids": ["nope"]})
        unknown_report = await client.post(RUNS, json={
            "schema_id": sid, "report_ids": ["00000000-0000-0000-0000-000000000000"]})
        not_indexed = await client.post(RUNS, json={
            "schema_id": sid, "report_ids": [unindexed.id]})
        listed = (await client.get(RUNS)).json()["runs"]
    async with api(another_invitee, model) as other:
        theirs = await other.get(f"{RUNS}/{accepted['run_id']}")
        # ...but a schema is anyone's to run.
        can_run = await other.post(RUNS, json={"schema_id": sid, "report_ids": reports[:1]})
    async with api(invitee, None) as unconfigured:
        no_model = await unconfigured.post(RUNS, json={"schema_id": sid,
                                                       "report_ids": reports[:1]})

    assert unknown_field.status_code == 422
    assert unknown_report.status_code == 404
    assert not_indexed.status_code == 422
    assert accepted["run_id"] in [r["id"] for r in listed]
    assert theirs.status_code == 404
    assert can_run.status_code == 202
    assert no_model.status_code == 503


async def test_a_run_report_scores_like_an_extraction_record(
    api, invitee, reports, session_factory, store, fakes
) -> None:
    model = AnsweringClient({"REV": 100.0, "OI": 5.0})
    async with api(invitee, model) as client:
        version = await _publish(client, "Scored", TOTALS, GROUPS)
        accepted = await _run(client, {"schema_id": version["schema_id"],
                                       "report_ids": reports[:1]})
        await _work(session_factory, store, fakes, accepted, model)
        record = (await client.get(
            f"{RUNS}/{accepted['run_id']}/reports/{reports[0]}/record"
        )).json()

    import importlib.util

    script = SCORE_PIPELINE
    spec = importlib.util.spec_from_file_location("score_pipeline", script)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    facts = module.facts_from_extraction(record)
    assert facts == {"REV": 100.0, "OI": 5.0, "TI": 105.0, "AUD": 1.0}
    assert record["doc_id"] == reports[0]
    assert record["basis"] in ("standalone", "consolidated")


async def test_a_crashed_run_is_failed_and_can_be_retried(
    api, invitee, reports, session_factory, store, fakes, monkeypatch
) -> None:
    """An unexpected crash marks the job failed (terminal, never redelivered
    to completion), so the run must be failed too -- else it reads `running`
    forever and refuses a retry."""
    import fdi.modules.extraction.services.execution as extraction_runs

    model = AnsweringClient()
    async with api(invitee, model) as client:
        version = await _publish(client, "Crash", TOTALS, GROUPS)
        accepted = await _run(client, {"schema_id": version["schema_id"],
                                       "report_ids": reports[:1]})

        async def crash(*_args, **_kwargs):
            raise RuntimeError("worker lost its database")

        monkeypatch.setattr(extraction_runs, "execute_run", crash)
        with pytest.raises(RuntimeError):
            await _work(session_factory, store, fakes, accepted, model)
        monkeypatch.undo()
        crashed = (await client.get(f"{RUNS}/{accepted['run_id']}")).json()
        retry = await client.post(f"{RUNS}/{accepted['run_id']}/retry")
        await _work(session_factory, store, fakes, retry.json(), model)
        retried = (await client.get(f"{RUNS}/{retry.json()['run_id']}")).json()

    assert crashed["status"] == "failed"
    assert "worker lost its database" in crashed["error"]
    assert retry.status_code == 202
    assert retried["status"] == "succeeded"
    assert sorted(p for call in model.calls for p in call) == ["AUD", "OI", "REV"]


async def test_an_extraction_run_is_one_trace(
    api, invitee, reports, session_factory, store, fakes
) -> None:
    """O4 (#105): the worker's run of a structured extraction is ONE
    `extraction.run` trace root, with an `extract.field` generation per model
    call under it -- Langfuse names it `extraction.run`, session = the run."""
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    from fdi.observability import tracing
    from fdi.observability.langfuse import LangfuseConfig, LangfuseSpanProcessor
    from tests.integration.extraction_support import PolicyExtractor

    model = PolicyExtractor(AnsweringClient())
    raw, mapped = InMemorySpanExporter(), InMemorySpanExporter()
    async with api(invitee, model) as client:
        version = await _publish(client, "Traced", TOTALS, GROUPS)
        accepted = await _run(client, {"schema_id": version["schema_id"],
                                       "report_ids": reports[:2], "force_field_ids": []})
        tracing.reset_tracing()
        tracing.configure_tracing(
            service="test", sample_ratio=0.0, exporter=raw,
            langfuse=LangfuseSpanProcessor(mapped, config=LangfuseConfig(
                host="http://lf", public_key="p", secret_key="s"), batch=False))
        try:
            await _work(session_factory, store, fakes, accepted, model)
        finally:
            tracing.reset_tracing()
        run = (await client.get(f"{RUNS}/{accepted['run_id']}")).json()

    assert run["status"] == "succeeded"
    spans = raw.get_finished_spans()
    (root,) = [s for s in spans if s.name == "extraction.run"]
    attrs = dict(root.attributes or {})
    assert attrs["fdi.extraction_run_id"] == accepted["run_id"]
    assert attrs["fdi.draft"] is False and attrs["fdi.status"] == "succeeded"
    assert attrs.get("fdi.invitee_id")
    calls = [s for s in spans if s.name == "model.call"]
    assert len(calls) == len(model.inner.calls) > 0
    assert all(s.context.trace_id == root.context.trace_id for s in calls)
    for c in calls:
        a = dict(c.attributes or {})
        assert a["fdi.operation"] == "extract.field"
        assert a["gen_ai.response.model"] == PolicyExtractor.SERVED_MODEL
        assert a["fdi.llm.json_ok"] is True

    view = [dict(s.attributes or {}) for s in mapped.get_finished_spans()]
    assert {v["langfuse.trace.name"] for v in view} == {"extraction.run"}
    assert {v["langfuse.session.id"] for v in view} == {accepted["run_id"]}
    gens = [v for v in view if v["langfuse.observation.type"] == "generation"]
    assert len(gens) == len(calls)
    roots = [s for s in mapped.get_finished_spans() if s.parent is None]
    assert [s.name for s in roots] == ["extraction.run"]


class _MetaRecorder(AnsweringClient):
    """AnsweringClient that also keeps each call's CallMeta and system text."""

    def __init__(self) -> None:
        super().__init__()
        self.metas: list[object] = []
        self.systems: list[str] = []

    def extract(self, *, system: str, user: str, meta: object = None):  # type: ignore[no-untyped-def]
        self.metas.append(meta)
        self.systems.append(system)
        return super().extract(system=system, user=user, meta=meta)


async def test_extraction_uses_pinned_extract_model(
    api, invitee, reports, session_factory, store, fakes
) -> None:
    """Registry R2 (#118, spec sec 5.2/5.3): an extraction run pins its
    versions at start. After an `extract.field` model change the next run
    calls the new deployment and reuses none of the reads made with the old
    one (the read-cache key carries the pinned deployment)."""
    from decimal import Decimal

    from sqlalchemy import delete

    from fdi.modules.extraction.domain.extractor import EXTRACT_UNIT_PROMPT
    from fdi.modules.jobs import execute_job
    from fdi.modules.llmops.models import ModelConfigRow, PromptVersionRow
    from fdi.modules.llmops.repository import LlmRegistryRepository
    from fdi.modules.llmops.services.resolver import LlmRegistry, fallback_versions
    from fdi.modules.llmops.services.seed import seed_registry
    from fdi.shared.llm.call import Operation
    from fdi.workers.composition import ALL_PROMPTS

    model = _MetaRecorder()
    embedder, vector_store = fakes
    async with api(invitee, model) as client:
        async with session_factory() as s:
            await s.execute(delete(PromptVersionRow))
            await s.execute(delete(ModelConfigRow))
            await seed_registry(s, get_settings(), ALL_PROMPTS, code_revision=None)
            await s.commit()
        registry = LlmRegistry(session_factory, refresh_seconds=0.0,
                               fallback=fallback_versions(get_settings(), ALL_PROMPTS))

        async def work(accepted: dict) -> None:
            await execute_job(accepted["job_id"], job_services(
                session_factory, store, extractor_client=model, embedder=embedder,
                vector_store=vector_store, llm_registry=registry))

        version = await _publish(client, "Pinned model", TOTALS, GROUPS)
        body = {"schema_id": version["schema_id"], "report_ids": reports[:1]}
        await work(await _run(client, body))
        first_calls = len(model.calls)

        async with session_factory() as s:
            repo = LlmRegistryRepository(s)
            draft = await repo.create_model_draft(
                Operation.EXTRACT_FIELD.value, deployment="gpt-next-deployment",
                model="gpt-next", temperature=0.0, prices=(Decimal("1"), Decimal("4")),
                user_id=None, note=None)
            await repo.make_live("model", draft.id, user_id=None, eval_run_id=None)
            await s.commit()

        second = await _run(client, body)
        await work(second)
        run = (await client.get(f"{RUNS}/{second['run_id']}")).json()

    assert first_calls > 0
    assert len(model.calls) == 2 * first_calls, "no read made with the old model is reused"
    assert "reused" not in run["reports"][0]["counts"]
    old, new = model.metas[:first_calls], model.metas[first_calls:]
    assert {(m.model.deployment, m.model.version) for m in old} == {  # type: ignore[attr-defined]
        (get_settings().gpt_deployment, 1)}
    assert {(m.model.deployment, m.model.version) for m in new} == {  # type: ignore[attr-defined]
        ("gpt-next-deployment", draft.version)}
    assert {m.prompt_hash for m in model.metas} == {EXTRACT_UNIT_PROMPT.hash}  # type: ignore[attr-defined]
    assert set(model.systems) == {EXTRACT_UNIT_PROMPT.text}


async def test_an_extraction_and_its_retry_sent_again_are_one_run_each(
    api, invitee, reports, session_factory, store, fakes
) -> None:
    flaky = AnsweringClient(fail=lambda paths: "AUD" in paths)
    async with api(invitee, flaky) as client:
        version = await _publish(client, "Sent again", TOTALS, GROUPS)
        body = {"schema_id": version["schema_id"], "report_ids": reports[:1]}
        first, again = [await client.post(
            RUNS, json=body, headers={"Idempotency-Key": "start"}) for _ in range(2)]
        assert first.status_code == 202, first.text
        assert (again.status_code, again.json()) == (202, first.json())
        await _work(session_factory, store, fakes, first.json(), flaky)
        retry, retry_again = [await client.post(
            f"{RUNS}/{first.json()['run_id']}/retry", headers={"Idempotency-Key": "start"})
            for _ in range(2)]
        listed = (await client.get(RUNS)).json()["runs"]
    assert retry.status_code == 202, retry.text
    assert (retry_again.status_code, retry_again.json()) == (202, retry.json())
    assert {r["run_id"] for r in listed} == {first.json()["run_id"], retry.json()["run_id"]}
