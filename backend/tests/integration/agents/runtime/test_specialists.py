"""S8's specialists through the supervisor, end to end: what an Invitee ends up
with -- Extracted values, Metric results, comparison verdicts, Findings, a
Research report -- for fixture Reports and a scripted model, over the real
tools, database, checkpointer and object store. Never node order.

* Workflow A: the Extraction agent adds a Field and extracts ONLY it (one S3
  model call per Report); asking again extracts nothing; forcing a re-read of
  a value the Invitee corrected waits for their Approval.
* Analytics: FDI computes the Metric; the agent's figures verify against it;
  the narrative is verified by the Verification agent; results are saved.
* Workflow C: a historical comparison is served from Financial facts with no
  retrieval call; a basis mismatch is `not_comparable` with the reason.
* Reporting: a report naming an unverified figure is refused by the rule; a
  plan's reporting task writes one from the run's verified Findings.
* Idempotency: a run that crashes after saving resumes without saving twice;
  a crashed extraction step resumes its Extraction run, not a second one.
"""

import uuid
from collections.abc import Mapping, Sequence

import pytest
from sqlalchemy import func, select

from fdi.modules.agents.domain.responses import AgentResponse
from fdi.modules.agents.domain.runtime import Budget
from fdi.modules.agents.repositories.runs import AgentRunRepository
from fdi.modules.agents.runtime.execution import RunContext
from fdi.modules.agents.runtime.runs import AgentRunService
from fdi.modules.extraction.models import ExtractionRun
from fdi.modules.extraction.services.runs import ExtractionService
from fdi.modules.extraction.services.schemas import SchemaService
from fdi.modules.research.models import (
    AnalyticsResultRow,
    ComparisonResultRow,
    ResearchFindingRow,
    ResearchReportRow,
)
from fdi.modules.research.repository import ResearchRepository
from fdi.modules.research.services.sessions import ResearchService
from fdi.modules.research.supervisor.graph import SupervisorGraph
from fdi.modules.research.supervisor.state import SUPERVISOR_GRAPH
from fdi.modules.retrieval.ports.embeddings import FakeEmbeddingClient
from fdi.modules.retrieval.ports.vector import FakeVectorStore
from tests.integration.agents.runtime.conftest import BIG_BUDGET, event_types, run_row
from tests.integration.agents.runtime.supervisor_support import (
    Acme,
    RoleAgent,
    call,
    last_tool_result,
    reply,
    seed_acme,
    text,
)
from tests.integration.extraction_support import AnsweringClient, indexed_report

pytestmark = pytest.mark.integration


@pytest.fixture
async def acme(session_factory, store) -> Acme:
    return await seed_acme(session_factory, store)


async def _submit(session_factory, user_id, question: str, *, budget: Budget = BIG_BUDGET,
                  research_session_id: str | None = None,
                  company_id: str | None = None) -> str:
    async with session_factory() as s:
        submitted = await AgentRunService.submit(
            s, SupervisorGraph(), user_id=user_id, request=question, params={},
            base_budget=budget, correlation_id=str(uuid.uuid4()),
            research_session_id=research_session_id, company_id=company_id)
        await s.commit()
    return submitted.run_id


def _runtime(make_runtime, agent, **kw):  # type: ignore[no-untyped-def]
    return make_runtime(agent, graphs={SUPERVISOR_GRAPH: SupervisorGraph()}, **kw)


async def _session(session_factory, user_id: str, company_id: str | None = None) -> str:
    async with session_factory() as s:
        row = await ResearchService(s).create(user_id, title="ACME profitability",
                                              company_id=company_id)
        await s.commit()
        return row.id


async def _invocations(session_factory, run_id: str):  # type: ignore[no-untyped-def]
    async with session_factory() as s:
        return await AgentRunRepository(s).invocations(run_id)


def _plan(*tasks: Mapping[str, object]) -> AgentResponse:
    return reply({"tasks": list(tasks)})


def _investigate(names: Sequence[str] = (), years: Sequence[str] = ()) -> AgentResponse:
    return reply({"intent": "investigation", "company_names": list(names),
                  "fiscal_years": list(years), "basis": "consolidated"})


# --------------------------------------------------------------------------
# Workflow A: Extraction
# --------------------------------------------------------------------------


GROUPS = [{"key": "pl", "title": "Profit and Loss", "retrieval_query": "Revenue"}]
FIELDS = [{"name": "Revenue", "tag": "REV", "group": "pl"},
          {"name": "Other income", "tag": "OI", "group": "pl"}]


@pytest.fixture
def fakes() -> tuple[FakeEmbeddingClient, FakeVectorStore]:
    return FakeEmbeddingClient(dim=8), FakeVectorStore()


@pytest.fixture
async def reports(session_factory, store, fakes) -> list[str]:
    embedder, vector_store = fakes
    return [await indexed_report(session_factory, store, embedder=embedder,
                                 vector_store=vector_store) for _ in range(3)]


async def _own_schema(session_factory, user_id: str) -> str:
    async with session_factory() as s:
        service = SchemaService(s, user_id)
        schema = await service.create(name="My statements", description="")
        draft = await service.draft(schema.id)
        draft = await service.replace_draft(schema.id, revision=draft.revision,
                                            fields=FIELDS, groups=GROUPS)
        await service.publish(schema.id, revision=draft.revision, notes="v1")
        await s.commit()
        return schema.id


def _extraction_script(schema_id: str, reports: list[str], *,
                       force: bool = False) -> dict[str, list[object]]:
    run_args: dict[str, object] = {"schema_id": schema_id, "report_ids": reports,
                                   "field_ids": ["CAPEXP"]}
    if force:
        run_args["force_field_ids"] = ["CAPEXP"]
    return {
        "understand": [_investigate()],
        "plan": [_plan({"key": "t1", "specialist": "extraction",
                        "description": "Add Capital expenditure and extract it"})],
        "extraction": [
            call("add_extraction_field", schema_id=schema_id, field_name="Capital expenditure",
                 tag="CAPEXP", group="pl"),
            call("run_extraction", call_id="c2", **run_args),
            reply({"summary": "Extracted capital expenditure", "claims": [
                {"text": "Capital expenditure was extracted from three Reports",
                 "kind": "qualitative", "evidence_ids": []}]}),
        ],
        "verify": [reply({"verdicts": [{"claim_id": "t1.1", "verdict": "unsupported"}]})],
    }


async def _extraction_runs(session_factory, user_id: str) -> int:
    async with session_factory() as s:
        return int((await s.execute(select(func.count()).select_from(ExtractionRun)
                                    .where(ExtractionRun.user_id == user_id))).scalar_one())


async def test_workflow_a_adds_a_field_and_extracts_only_it_then_reuses_it(
    session_factory, make_runtime, user_id, reports, fakes
) -> None:
    embedder, vector_store = fakes
    schema_id = await _own_schema(session_factory, user_id)
    model = AnsweringClient({"CAPEXP": 1234.0})
    agent = RoleAgent(_extraction_script(schema_id, reports))
    runtime = _runtime(make_runtime, agent, extractor=model, embedder=embedder,
                       vector_store=vector_store)
    run_id = await _submit(session_factory, user_id,
                           "Add Capital Expenditure and pull it from these three Reports")
    assert await runtime.execute(run_id, 1) == "completed"

    # One S3 model call per Report, for the new Field only.
    assert model.calls == [["CAPEXP"]] * 3
    made = await _invocations(session_factory, run_id)
    run_call = next(i for i in made if i.tool == "run_extraction")
    assert run_call.write_class == "controlled_write" and run_call.status == "completed"
    values = [v for r in run_call.result["reports"] for v in r["values"]]
    assert [v["value"] for v in values] == [1234.0] * 3
    assert {v["tag"] for v in values} == {"CAPEXP"}
    assert "extraction.planned" in await event_types(session_factory, run_id)
    async with session_factory() as s:
        tasks = await AgentRunRepository(s).tasks(run_id)
        view = await SchemaService(s, user_id).version(schema_id, None)
    assert "extraction" in {t.specialist for t in tasks}
    assert view.summary.version == 2 and "CAPEXP" in {f.tag for f in view.fields}

    # Asking again: nothing is stale, so nothing is read and no run is made.
    agent2 = RoleAgent(_extraction_script(schema_id, reports))
    again = _runtime(make_runtime, agent2, extractor=model, embedder=embedder,
                     vector_store=vector_store)
    run2 = await _submit(session_factory, user_id, "Add Capital Expenditure again")
    assert await again.execute(run2, 1) == "completed"
    assert model.calls == [["CAPEXP"]] * 3
    second = next(i for i in await _invocations(session_factory, run2)
                  if i.tool == "run_extraction")
    assert second.result["status"] == "reused" and second.result["extraction_run_id"] is None
    assert await _extraction_runs(session_factory, user_id) == 1
    async with session_factory() as s:
        view = await SchemaService(s, user_id).version(schema_id, None)
    assert view.summary.version == 2  # re-adding the tag changed nothing


async def test_forcing_a_re_read_of_a_corrected_value_waits_for_approval(
    session_factory, make_runtime, user_id, reports, fakes
) -> None:
    embedder, vector_store = fakes
    schema_id = await _own_schema(session_factory, user_id)
    model = AnsweringClient({"CAPEXP": 1234.0})
    first = _runtime(make_runtime, RoleAgent(_extraction_script(schema_id, reports)),
                     extractor=model, embedder=embedder, vector_store=vector_store)
    assert await first.execute(await _submit(session_factory, user_id, "Add capex"), 1) \
        == "completed"
    async with session_factory() as s:
        service = ExtractionService(s, user_id)
        view = await SchemaService(s, user_id).version(schema_id, None)
        capex = next(f.field_id for f in view.fields if f.tag == "CAPEXP")
        table = await service.report_values(reports[0], schema_id=schema_id, version=None)
        read_id = next(v.read_id for v in table.rows[0].values if v.field_id == capex)
        assert read_id is not None
        await service.review(read_id, action="corrected", value=1500.0, note="per note 12")
        await s.commit()

    agent = RoleAgent(_extraction_script(schema_id, reports, force=True))
    runtime = _runtime(make_runtime, agent, extractor=model, embedder=embedder,
                       vector_store=vector_store)
    run_id = await _submit(session_factory, user_id, "Re-read capital expenditure")
    assert await runtime.execute(run_id, 1) == "awaiting_approval"
    async with session_factory() as s:
        (approval,) = await AgentRunRepository(s).approvals(run_id)
    assert (approval.status, approval.action) == ("pending", "overwrite_reviewed_values")
    assert "values=1" in approval.arguments_summary
    assert model.calls == [["CAPEXP"]] * 3  # nothing re-read yet

    async with session_factory() as s:
        await AgentRunService.decide_approval(s, run_id, approval.id, user_id=user_id,
                                              approve=True)
        await s.commit()
    assert await runtime.execute(run_id, 2) == "completed"
    assert model.calls == [["CAPEXP"]] * 6  # forced: read again, once, after approval
    run_call = next(i for i in await _invocations(session_factory, run_id)
                    if i.tool == "run_extraction")
    assert run_call.write_class == "consequential_write" and run_call.status == "completed"


async def test_rejecting_the_re_read_ends_the_run_s_work_with_why(
    session_factory, make_runtime, user_id, reports, fakes
) -> None:
    """UX4 (#85, ADR-0021): the Approval says why and what it would change;
    a rejection (with the Invitee's note) stops the task, dispatches nothing
    more, and the run ends `completed_partial` on `approval_rejected`."""
    from fdi.modules.agents.routers.events import RUN_EVENT_PAYLOADS

    embedder, vector_store = fakes
    schema_id = await _own_schema(session_factory, user_id)
    model = AnsweringClient({"CAPEXP": 1234.0})
    first = _runtime(make_runtime, RoleAgent(_extraction_script(schema_id, reports)),
                     extractor=model, embedder=embedder, vector_store=vector_store)
    first_run = await _submit(session_factory, user_id, "Add capex")
    assert await first.execute(first_run, 1) == "completed"
    async with session_factory() as s:
        service = ExtractionService(s, user_id)
        view = await SchemaService(s, user_id).version(schema_id, None)
        capex = next(f.field_id for f in view.fields if f.tag == "CAPEXP")
        table = await service.report_values(reports[0], schema_id=schema_id, version=None)
        read_id = next(v.read_id for v in table.rows[0].values if v.field_id == capex)
        assert read_id is not None
        await service.review(read_id, action="corrected", value=1500.0, note="per note 12")
        await s.commit()

    runtime = _runtime(make_runtime, RoleAgent(_extraction_script(schema_id, reports, force=True)),
                       extractor=model, embedder=embedder, vector_store=vector_store)
    run_id = await _submit(session_factory, user_id, "Re-read capital expenditure")
    assert await runtime.execute(run_id, 1) == "awaiting_approval"
    async with session_factory() as s:
        rows = await AgentRunRepository(s).events(run_id)
    (asked,) = [r.payload for r in rows if r.type == "approval.requested"]
    assert asked["action"] == "overwrite_reviewed_values" and asked["agent"] == "extraction"
    assert asked["reason"] == "Reading again would overwrite 1 value you accepted or corrected."
    assert asked["impact"] == ("1 reviewed value in 1 Field across 1 Report would be replaced "
                               "by a new reading.")

    async with session_factory() as s:
        await AgentRunService.decide_approval(s, run_id, str(asked["approval_id"]),
                                              user_id=user_id, approve=False,
                                              note="Keep my correction")
        await s.commit()
    assert await runtime.execute(run_id, 2) == "completed_partial"
    run = await run_row(session_factory, run_id)
    assert run.stop_reason == "approval_rejected"
    assert model.calls == [["CAPEXP"]] * 3  # nothing was read again
    async with session_factory() as s:
        rows = await AgentRunRepository(s).events(run_id)
        tasks = await AgentRunRepository(s).tasks(run_id)
    extraction = next(t for t in tasks if t.specialist == "extraction")
    assert extraction.status == "cancelled"
    assert extraction.error == "stopped: approval_rejected"
    (decided,) = [r.payload for r in rows if r.type == "approval.decided"]
    assert decided["note"] == "Keep my correction" and decided["decision"] == "rejected"
    rejected = [r.payload for r in rows if r.type == "tool.completed" and r.payload.get("rejected")]
    assert [p["tool"] for p in rejected] == ["run_extraction"]
    for r in rows:
        if r.type in RUN_EVENT_PAYLOADS:
            RUN_EVENT_PAYLOADS[r.type].model_validate(r.payload)


# --------------------------------------------------------------------------
# Analytics
# --------------------------------------------------------------------------


def _metric_claims(messages: list[dict[str, object]]) -> AgentResponse:
    """The Analytics agent's findings, quoting FDI's computed values exactly."""
    result = last_tool_result(messages)
    claims: list[dict[str, object]] = []
    for r in result["results"]:  # type: ignore[union-attr]
        if r["status"] == "ok" and r["value"] is not None:
            claims.append({"text": f"PAT margin was {r['value']}% in {r['fiscal_year']}",
                           "kind": "figure", "metric": "pat_margin",
                           "fiscal_year": r["fiscal_year"], "basis": "consolidated",
                           "value": r["value"], "unit": "percent",
                           "evidence_ids": [i["evidence_id"] for i in r["inputs"]]})
    claims.append({"text": "Profit after tax and revenue from operations both rose",
                   "kind": "qualitative", "evidence_ids": list(result["evidence_ids"])})
    return reply({"summary": "PAT margin computed", "claims": claims})


async def test_analytics_computes_explains_and_saves_into_the_session(
    session_factory, make_runtime, user_id, acme
) -> None:
    session_id = await _session(session_factory, user_id, acme.company_id)
    agent = RoleAgent({
        "understand": [_investigate([acme.name], ["FY2024-25", "FY2025-26"])],
        "plan": [_plan({"key": "t1", "specialist": "analytics",
                        "description": "Analyse profitability over the two years"})],
        "analytics": [call("calculate_metric", metric="pat_margin",
                           fiscal_years=["FY2024-25", "FY2025-26"]), _metric_claims],
        "verify": [reply({"verdicts": [{"claim_id": "t1.2", "verdict": "supported",
                                        "rationale": "the facts say so"}]})],
        "synthesize": [text("PAT margin is shown with its inputs [1].")],
    })
    run_id = await _submit(session_factory, user_id, "Analyse ACME's profitability",
                           research_session_id=session_id)
    assert await _runtime(make_runtime, agent).execute(run_id, 1) == "completed"

    run = await run_row(session_factory, run_id)
    figures = [c for c in run.result["claims"] if c["kind"] == "figure"]
    assert figures and all(c["status"] == "verified" for c in figures)
    reconciled = {ch["check"]: ch["passed"] for ch in figures[0]["checks"]}
    assert reconciled["reconciliation"] is True  # FDI recomputed the Metric
    assert run.result["research_session_id"] == session_id
    # The Research agent no longer calculates; the Analytics agent did.
    assert {i.tool for i in await _invocations(session_factory, run_id)} == {
        "calculate_metric"}
    async with session_factory() as s:
        (finding,) = (await s.scalars(select(ResearchFindingRow).where(
            ResearchFindingRow.session_id == session_id))).all()
        saved = (await s.scalars(select(AnalyticsResultRow).where(
            AnalyticsResultRow.session_id == session_id))).all()
        snapshots = await ResearchRepository(s).snapshots(session_id)
    assert finding.type == "analysis" and finding.run_id == run_id
    assert {a.fiscal_year for a in saved} == {"FY2024-25", "FY2025-26"}
    assert all(a.formula and a.inputs for a in saved if a.status == "ok")
    assert snapshots and all(s.found and s.content for s in snapshots)
    assert "findings.saved" in await event_types(session_factory, run_id)


# --------------------------------------------------------------------------
# Workflow C: Comparison
# --------------------------------------------------------------------------


def _comparison_claims(messages: list[dict[str, object]]) -> AgentResponse:
    result = last_tool_result(messages)
    claims = [{"text": f"Other income was ₹{v['printed']} crore in {v['fiscal_year']}",
               "kind": "figure", "concept": "TOTOTIN", "fiscal_year": v["fiscal_year"],
               "basis": v["basis"], "value": v["printed"], "unit": "crore",
               "evidence_ids": v["evidence_ids"]}
              for v in result["values"] if v["value"] is not None]  # type: ignore[union-attr]
    return reply({"summary": "Compared other income", "claims": claims})


async def test_workflow_c_compares_from_facts_and_refuses_a_basis_mismatch(
    session_factory, make_runtime, user_id, acme
) -> None:
    session_id = await _session(session_factory, user_id, acme.company_id)
    years = [{"fiscal_year": "FY2024-25"}, {"fiscal_year": "FY2025-26"}]
    agent = RoleAgent({
        "understand": [_investigate([acme.name], ["FY2024-25", "FY2025-26"])],
        "plan": [_plan({"key": "t1", "specialist": "comparison",
                        "description": "Compare other income from FY2024-25 to FY2025-26"})],
        "comparison": [
            call("compare", mode="historical", concept="TOTOTIN", subjects=years),
            call("compare", call_id="c2", mode="historical", concept="TOTOTIN", subjects=[
                {"fiscal_year": "FY2024-25", "basis": "consolidated"},
                {"fiscal_year": "FY2025-26", "basis": "standalone"}]),
            lambda messages: _comparison_claims(messages[:-1]),  # the comparable one
        ],
        "synthesize": [text("Other income compared across the two years [1][2].")],
    })
    run_id = await _submit(session_factory, user_id, "Compare ACME's other income",
                           research_session_id=session_id)
    assert await _runtime(make_runtime, agent).execute(run_id, 1) == "completed"

    made = await _invocations(session_factory, run_id)
    assert [i.tool for i in made] == ["compare", "compare"]  # facts first: no retrieval
    ok, mixed = (i.result for i in made)
    assert ok["comparable"] is True and ok["verdicts"][0]["change"] == "440"
    assert mixed["comparable"] is False
    assert "basis_mismatch:consolidated,standalone" in mixed["reasons"]
    assert mixed["needs_report_text"]  # no standalone fact: retrieval is the fallback
    result = (await run_row(session_factory, run_id)).result
    assert [c["status"] for c in result["claims"]] == ["verified", "verified"]
    async with session_factory() as s:
        saved = (await s.scalars(select(ComparisonResultRow).where(
            ComparisonResultRow.session_id == session_id)
            .order_by(ComparisonResultRow.comparable.desc()))).all()
    assert [(c.mode, c.measure, c.comparable) for c in saved] == [
        ("historical", "TOTOTIN", True), ("historical", "TOTOTIN", False)]
    assert "basis_mismatch:consolidated,standalone" in saved[1].reasons


# --------------------------------------------------------------------------
# Reporting from a plan, and idempotency
# --------------------------------------------------------------------------


def _revenue(acme: Acme) -> dict[str, object]:
    return {"text": "Revenue from operations was ₹2,67,021 crore in FY2025-26",
            "kind": "figure", "evidence_ids": [acme.fact("RFOGRS")], "concept": "RFOGRS",
            "fiscal_year": "FY2025-26", "basis": "consolidated", "value": "2,67,021",
            "unit": "crore"}


def _report_body(figure: str) -> AgentResponse:
    return text('{"title": "ACME FY2025-26", "sections": [{"heading": "Revenue", '
                f'"paragraphs": [{{"text": "Revenue was ₹{figure} crore [1].", '
                '"claims": [1]}]}]}')


def _reporting_plan(acme: Acme, *report: AgentResponse) -> RoleAgent:
    return RoleAgent({
        "understand": [_investigate([acme.name], ["FY2025-26"])],
        "plan": [_plan({"key": "t1", "specialist": "research",
                        "description": "Find revenue for FY2025-26"},
                       {"key": "t2", "specialist": "reporting", "depends_on": ["t1"],
                        "description": "Write a short financial analysis",
                        "report_kind": "financial_analysis"})],
        "research": [call("get_financial_fact", concept="RFOGRS", fiscal_year="FY2025-26"),
                     reply({"claims": [_revenue(acme)]})],
        "synthesize": [text("Revenue was ₹2,67,021 crore [1].")],
        "reporting": list(report),
    })


async def test_a_reporting_task_writes_a_report_of_verified_findings_only(
    session_factory, make_runtime, user_id, acme, store
) -> None:
    agent = _reporting_plan(acme, _report_body("52,000"), _report_body("2,67,021"))
    run_id = await _submit(session_factory, user_id, "Write me a report on ACME's revenue")
    assert await _runtime(make_runtime, agent).execute(run_id, 1) == "completed"

    result = (await run_row(session_factory, run_id)).result
    session_id, report_id = result["research_session_id"], result["research_report_id"]
    assert session_id and report_id
    async with session_factory() as s:
        report = await s.get(ResearchReportRow, report_id)
        session = await ResearchRepository(s).get(session_id)
    assert report is not None and report.status == "ready" and report.run_id == run_id
    assert session is not None and session.user_id == user_id
    # The first body named an unverified figure: refused, never saved.
    saves = [i for i in await _invocations(session_factory, run_id)
             if i.tool == "save_research_report"]
    assert [i.status for i in saves] == ["failed", "completed"]
    assert "52000" in str(saves[0].error)
    md = (await store.get_bytes(report.exports["markdown"])).decode()
    assert "2,67,021" in md and "52,000" not in md
    assert "page 4" in md  # cited to its Report and page
    types = await event_types(session_factory, run_id)
    assert types.index("findings.saved") < types.index("report.saved")


async def test_a_run_that_crashes_after_saving_resumes_without_saving_twice(
    session_factory, make_runtime, user_id, acme, monkeypatch
) -> None:
    original = ResearchService.record_run
    crashed: list[bool] = []

    async def record_then_crash(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        recorded = await original(self, *args, **kwargs)
        if not crashed:
            crashed.append(True)
            await self._s.commit()  # the Findings are durable ...
            raise RuntimeError("worker lost after saving")  # ... the step is not
        return recorded

    monkeypatch.setattr(ResearchService, "record_run", record_then_crash)
    agent = _reporting_plan(acme, _report_body("2,67,021"))
    runtime = _runtime(make_runtime, agent)
    run_id = await _submit(session_factory, user_id, "Write me a report on ACME's revenue")
    with pytest.raises(RuntimeError):
        await runtime.execute(run_id, 1)
    async with session_factory() as s:
        await AgentRunService.resume(s, run_id, user_id)
        await s.commit()
    assert await runtime.execute(run_id, 2) == "completed"

    result = (await run_row(session_factory, run_id)).result
    async with session_factory() as s:
        findings = (await s.scalars(select(ResearchFindingRow).where(
            ResearchFindingRow.session_id == result["research_session_id"]))).all()
        reports = (await s.scalars(select(ResearchReportRow).where(
            ResearchReportRow.session_id == result["research_session_id"]))).all()
    assert len(findings) == 1 and len(reports) == 1
    assert reports[0].status == "ready"


async def test_a_crashed_extraction_step_resumes_its_run_not_a_second_one(
    session_factory, make_runtime, user_id, reports, fakes, monkeypatch
) -> None:
    embedder, vector_store = fakes
    schema_id = await _own_schema(session_factory, user_id)
    model = AnsweringClient({"CAPEXP": 7.0})
    original = RunContext.record_tool_call
    crashed: list[bool] = []

    async def lose_the_record(self, row, *events):  # type: ignore[no-untyped-def]
        if row.tool == "run_extraction" and not crashed:
            crashed.append(True)
            raise RuntimeError("worker lost before recording the call")
        return await original(self, row, *events)

    monkeypatch.setattr(RunContext, "record_tool_call", lose_the_record)
    runtime = _runtime(make_runtime, RoleAgent(_extraction_script(schema_id, reports)),
                       extractor=model, embedder=embedder, vector_store=vector_store)
    run_id = await _submit(session_factory, user_id, "Add capex")
    with pytest.raises(RuntimeError):
        await runtime.execute(run_id, 1)
    async with session_factory() as s:
        await AgentRunService.resume(s, run_id, user_id)
        await s.commit()
    assert await runtime.execute(run_id, 2) == "completed"
    assert await _extraction_runs(session_factory, user_id) == 1
    assert model.calls == [["CAPEXP"]] * 3  # the resumed step paid nothing again
