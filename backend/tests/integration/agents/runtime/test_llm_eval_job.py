"""The `llm_eval` job (registry R4, #120; spec
docs/superpowers/specs/2026-12-02-prompt-model-registry-design.md sec 5.4):
the eval that covers a draft's operation, run on the SAME items for live and
for the draft, and the strict no-drop verdict -- without writing anything
live (sec 2 anti-goals).

It lives beside the agent runtime's tests because an S1 eval IS Agent runs:
it needs this directory's real checkpointer and selector loop. Nothing calls
Azure -- the model is a RoleAgent script and the FOG mapper a fake extractor.
The registry tables are shared with other modules, so each test seeds them."""

import contextlib
import json
import uuid
from collections.abc import AsyncIterator, Mapping, Sequence
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from fdi.modules.agents.domain.responses import AgentResponse
from fdi.modules.agents.models import AgentRunRow
from fdi.modules.agents.prompts import SYNTHESIZE
from fdi.modules.agents.repositories.runs import AgentRunRepository
from fdi.modules.agents.runtime.runs import AgentRunService
from fdi.modules.agents.tools.registry import eval_refusal
from fdi.modules.audit.models import AuditEventRow
from fdi.modules.documents import RegistryRepository
from fdi.modules.documents.models import Document, StageRun
from fdi.modules.evaluation.services.llm_eval import start as llm_eval_start
from fdi.modules.evaluation.services.llm_eval.common import (
    NEVER_EXERCISED,
    SPEND_CAP_REACHED,
    EvalRejected,
    EvalServices,
    RecentCosts,
)
from fdi.modules.evaluation.services.llm_eval.run import run_eval
from fdi.modules.evaluation.services.llm_eval.start import start_eval
from fdi.modules.extraction.domain.extractor import ExtractResult
from fdi.modules.jobs import JobRepository, execute_job
from fdi.modules.jobs.models import OutboxEventRow
from fdi.modules.llmops.domain.gate import ABANDONED, EVAL_DEADLINE_SECONDS
from fdi.modules.llmops.models import LlmEvalRun, ModelConfigRow, PromptVersionRow
from fdi.modules.llmops.repository import LlmRegistryRepository
from fdi.modules.llmops.services.registry.gate import NotAdmin
from fdi.modules.llmops.services.registry.resolver import LlmRegistry, Overrides, fallback_versions
from fdi.modules.llmops.services.registry.seed import seed_registry
from fdi.modules.research.supervisor.graph import SupervisorGraph
from fdi.modules.research.supervisor.state import SUPERVISOR_GRAPH
from fdi.modules.usage import UsagePrices
from fdi.modules.usage.models import LlmUsageEvent
from fdi.platform.config import get_settings
from fdi.shared.llm.call import Operation
from fdi.shared.llm.pricing import LlmCallUsage
from fdi.workers.composition import ALL_PROMPTS
from tests.integration.agents.runtime.conftest import BIG_BUDGET, submit_run
from tests.integration.agents.runtime.supervisor_support import (
    Acme,
    RoleAgent,
    call,
    reply,
    seed_acme,
)
from tests.integration.agents.runtime.supervisor_support import text as say
from tests.integration.conftest import job_services
from tests.integration.financial_fixtures import put_artifact

pytestmark = pytest.mark.integration

DRAFT_SYNTHESIZE = SYNTHESIZE.text + "\nEval job test: a draft synthesize prompt."
DRAFT_FOG = "Eval job test: a draft fog_mapping system prompt."
DRAFT_DEPLOYMENT = "gpt-eval-draft"
ISSUERS = ("TCS", "RIL", "REMC")


# --------------------------------------------------------------------------
# Fixtures
# --------------------------------------------------------------------------


@pytest.fixture
async def seeded(session_factory: async_sessionmaker[AsyncSession], stub_fdi_env: None
                 ) -> AsyncIterator[None]:
    """The registry as a fresh deploy leaves it: every code prompt live."""
    async with session_factory() as s:
        await s.execute(delete(PromptVersionRow))
        await s.execute(delete(ModelConfigRow))
        await seed_registry(s, get_settings(), ALL_PROMPTS, code_revision=None)
        await s.commit()
    yield


@pytest.fixture(autouse=True)
async def _no_eval_in_flight(session_factory) -> None:  # type: ignore[no-untyped-def]
    """`start_eval` runs one eval at a time; an eval another test left
    queued or running (on purpose, or by failing) must not block this one."""
    async with session_factory() as s:
        await s.execute(text("UPDATE llm_eval_run SET status = 'failed' "
                             "WHERE status IN ('queued', 'running')"))
        await s.commit()


@pytest.fixture
def registry(session_factory, seeded) -> LlmRegistry:  # type: ignore[no-untyped-def]
    return LlmRegistry(session_factory, refresh_seconds=0.0,
                       fallback=fallback_versions(get_settings(), ALL_PROMPTS))


@pytest.fixture
async def admin(session_factory, user_id: str) -> str:  # type: ignore[no-untyped-def]
    async with session_factory() as s:
        await s.execute(text("UPDATE app_user SET is_admin = true WHERE id = :id"),
                        {"id": user_id})
        await s.commit()
    return user_id


class Dispatcher:
    """Plays the agent worker for the outbox rows the eval publishes: each
    run is executed at once, in the order the rows were handed over."""

    def __init__(self, session_factory, runtime: AgentRunService) -> None:  # type: ignore[no-untyped-def]
        self._sessions = session_factory
        self._runtime = runtime
        self.runs: list[str] = []

    async def __call__(self, outbox_ids: Sequence[str]) -> None:
        for outbox_id in outbox_ids:
            async with self._sessions() as s:
                row = await s.get(OutboxEventRow, outbox_id)
                assert row is not None
                payload = dict(row.payload)
                row.published_at = func.now()
                await s.commit()
            self.runs.append(str(payload["run_id"]))
            # A worker: a run that crashes is failed, and the worker goes on.
            with contextlib.suppress(Exception):
                await self._runtime.execute(str(payload["run_id"]),
                                            int(str(payload["dispatch_version"])))


def _services(session_factory, store, registry, benchmark_dir: Path,  # type: ignore[no-untyped-def]
              **overrides: object) -> EvalServices:
    fields: dict[str, object] = {
        "session_factory": session_factory, "store": store, "registry": registry,
        "benchmark_dir": benchmark_dir, "supervisor": SupervisorGraph(),
        "base_budget": BIG_BUDGET, "spend_cap": None, "publish": None,
        "extractor": None, "judge_client": None, "schema": None,
        "extraction_schema_path": "", "prices": UsagePrices(1.0, 4.0), "usd_to_inr": 85.0,
        "code_revision": "test-revision", "poll_interval": 0.01,
        "child_timeout_seconds": 60.0,
    }
    fields.update(overrides)
    return EvalServices(**fields)  # type: ignore[arg-type]


async def _eval_row(session_factory, eval_id: str) -> LlmEvalRun:  # type: ignore[no-untyped-def]
    async with session_factory() as s:
        row = await s.get(LlmEvalRun, eval_id)
        assert row is not None
        return row


# --------------------------------------------------------------------------
# S1: two items about ACME; the draft synthesize prompt answers item 2 badly
# --------------------------------------------------------------------------


async def _acme_doc_key(session_factory, acme: Acme) -> str:  # type: ignore[no-untyped-def]
    async with session_factory() as s:
        doc = await s.get(Document, acme.doc_2026)
        assert doc is not None and doc.doc_key
        return doc.doc_key


def _s1_benchmark(root: Path, acme: Acme, doc_key: str, *, items: int = 2) -> Path:
    directory = root / "groundtruth" / "benchmark" / "v0"
    directory.mkdir(parents=True)
    gold = {"answerable": True,
            "values": [{"value": 267021, "unit": "INR crore", "tolerance": 0.5}],
            "evidence": [{"doc_key": doc_key, "page": 4}]}
    items = [{"id": f"fact_lookup:acme:revenue:{n}", "kind": "fact_lookup",
              "question": f"({n}) What was {acme.name}'s revenue from operations in "
                          "FY2025-26?", "doc_keys": [doc_key], "gold": gold}
             for n in range(1, items + 1)]
    (directory / "fact_lookup.json").write_text(
        json.dumps({"version": "v0", "kind": "fact_lookup", "items": items}), encoding="utf-8")
    return directory


def _revenue(acme: Acme) -> dict[str, object]:
    return {"text": "Revenue from operations was ₹2,67,021 crore in FY2025-26",
            "kind": "figure", "evidence_ids": [acme.fact("RFOGRS")], "concept": "RFOGRS",
            "fiscal_year": "FY2025-26", "basis": "consolidated", "value": "2,67,021",
            "unit": "crore"}


def _s1_agent(acme: Acme) -> RoleAgent:
    """Live answers both items with the verified figure. The draft answers
    item 1 the same and item 2 with no figure at all (a figure the answer
    policy did not verify would be replaced by the verified one)."""
    draft_answers = iter(["Revenue was ₹2,67,021 crore [1].",
                          "Revenue could not be determined from the filings."])

    def synthesize(messages: list[dict[str, object]]):  # type: ignore[no-untyped-def]
        if messages[0]["content"] == DRAFT_SYNTHESIZE:
            return say(next(draft_answers))
        return say("Revenue was ₹2,67,021 crore [1].")

    understand = reply({"intent": "lookup", "company_names": [acme.name],
                        "fiscal_years": ["FY2025-26"], "basis": "consolidated"})
    research = [call("get_financial_fact", concept="RFOGRS", fiscal_year="FY2025-26"),
                reply({"summary": "found", "claims": [_revenue(acme)]})]
    return RoleAgent({"understand": [understand] * 4, "research": research * 4,
                      "synthesize": [synthesize] * 4})


async def _synthesize_draft(session_factory) -> str:  # type: ignore[no-untyped-def]
    async with session_factory() as s:
        draft = await LlmRegistryRepository(s).create_prompt_draft(
            "synthesize", DRAFT_SYNTHESIZE, origin="screen", user_id=None, note=None)
        await s.commit()
        return draft.id


async def _start(session_factory, draft_id: str, kind: str, admin: str,  # type: ignore[no-untyped-def]
                 benchmark_dir: Path) -> LlmEvalRun:
    async with session_factory() as s:
        started = await start_eval(s, draft_row_id=draft_id, kind=kind, include_judge=False,
                                   user_id=admin, benchmark_dir=benchmark_dir)
        await s.commit()
    assert started.outbox_id  # the route publishes it after the commit
    return started.run


async def test_s1_eval_compares_live_and_draft_on_same_items(
    session_factory, store, make_runtime, admin, registry, tmp_path
) -> None:
    acme = await seed_acme(session_factory, store)
    benchmark = _s1_benchmark(tmp_path, acme, await _acme_doc_key(session_factory, acme))
    draft_id = await _synthesize_draft(session_factory)
    runtime = make_runtime(_s1_agent(acme), registry=registry,
                           graphs={SUPERVISOR_GRAPH: SupervisorGraph()})
    dispatcher = Dispatcher(session_factory, runtime)

    started = await _start(session_factory, draft_id, "prompt", admin, benchmark)
    assert started.status == "queued" and started.plan["kind"] == "s1"
    assert started.plan["items"] == ["fact_lookup:acme:revenue:1", "fact_lookup:acme:revenue:2"]
    await run_eval(started.id, _services(session_factory, store, registry, benchmark,
                                         publish=dispatcher))

    row = await _eval_row(session_factory, started.id)
    assert row.status == "failed", row.error
    assert row.verdict is not None and row.verdict["passed"] is False
    assert row.verdict["regressed_items"] == ["fact_lookup:acme:revenue:2"]
    assert row.verdict["drops"] == ["fact_lookup.accuracy 1.00→0.50",
                                    "fact_lookup.completion_rate 1.00→0.50"]
    live, draft = row.scores["live"], row.scores["draft"]
    assert set(live["items"]) == set(draft["items"]) == set(started.plan["items"])
    assert live["items"] == {"fact_lookup:acme:revenue:1": True,
                             "fact_lookup:acme:revenue:2": True}
    assert draft["items"]["fact_lookup:acme:revenue:2"] is False
    # Both sides ran exactly the same items, once each, on the right side.
    assert len(dispatcher.runs) == 4
    async with session_factory() as s:
        runs = list((await s.scalars(select(AgentRunRow).where(
            AgentRunRow.id.in_(dispatcher.runs)))).all())
        jobs = {r.id: await JobRepository(s).get(r.api_job_id or "") for r in runs}
    sides: dict[str, list[str]] = {"live": [], "draft": []}
    for r in runs:
        job = jobs[r.id]
        assert job is not None and job.kind == "llm_eval"
        sides[str(job.params["side"])].append(str(job.params["item_id"]))
        assert r.status == "completed"
    assert sorted(sides["live"]) == sorted(sides["draft"]) == started.plan["items"]
    # The Markdown report is in the store, and every item has its trace slot.
    assert row.report_key and row.report_key.startswith("eval/")
    report = (await store.get_bytes(row.report_key)).decode("utf-8")
    assert "fact_lookup:acme:revenue:2" in report and "FAILED" in report
    assert set(row.scores["trace_ids"]) == set(started.plan["items"])
    assert row.finished_at is not None


class SidedJudge:
    """Says every claim is supported on the first (live) call and none on
    the second (draft): judge scores that must never reach the verdict."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, object]] = []

    def complete(self, messages, tools, *, meta=None, require_tool=False):  # type: ignore[no-untyped-def]
        self.calls.append((str(messages[0]["content"]), meta))
        supported = len(self.calls) == 1
        return AgentResponse(
            content=json.dumps({"claims": [{"index": 0, "supported": supported}]}),
            usage=LlmCallUsage(model="gpt-test", input_tokens=20, output_tokens=5,
                               duration_ms=1))


async def test_the_judge_is_pinned_and_never_gates(
    session_factory, store, make_runtime, admin, registry, tmp_path
) -> None:
    acme = await seed_acme(session_factory, store)
    doc_key = await _acme_doc_key(session_factory, acme)
    directory = tmp_path / "groundtruth" / "benchmark" / "v0"
    directory.mkdir(parents=True)
    item = {"id": "research:acme:revenue", "kind": "research",
            "question": f"What was {acme.name}'s revenue from operations in FY2025-26?",
            "doc_keys": [doc_key],
            "gold": {"answerable": True, "evidence": [{"doc_key": doc_key, "page": 4}],
                     "required_claims": ["Revenue from operations was 2,67,021 crore"]}}
    (directory / "research.json").write_text(json.dumps(
        {"version": "v0", "kind": "research", "items": [item]}), encoding="utf-8")
    judge_text = "Eval job test: the live judge prompt, v1."
    async with session_factory() as s:
        repo = LlmRegistryRepository(s)
        judge = await repo.create_prompt_draft("eval_judge", judge_text, origin="screen",
                                               user_id=None, note=None)
        await repo.make_live("prompt", judge.id, user_id=None, eval_run_id=None)
        await s.commit()
    draft_id = await _synthesize_draft(session_factory)
    runtime = make_runtime(_s1_agent(acme), registry=registry,
                           graphs={SUPERVISOR_GRAPH: SupervisorGraph()})
    async with session_factory() as s:
        started = (await start_eval(s, draft_row_id=draft_id, kind="prompt",
                                    include_judge=True, user_id=admin,
                                    benchmark_dir=directory)).run
        await s.commit()
    assert started.plan["judged_items"] == ["research:acme:revenue"]
    judge_client = SidedJudge()
    await run_eval(started.id, _services(
        session_factory, store, registry, directory,
        publish=Dispatcher(session_factory, runtime), judge_client=judge_client))

    row = await _eval_row(session_factory, started.id)
    # Both sides answered alike: the verdict passes, whatever the judge said.
    assert row.status == "passed", (row.error, row.verdict)
    assert row.verdict == {"passed": True, "drops": [], "regressed_items": []}
    assert row.scores["judge"]["live"]["supported_claims"] == 1
    assert row.scores["judge"]["draft"]["supported_claims"] == 0
    # The judge ran on the PINNED eval_judge prompt and eval.judge model.
    assert [system for system, _ in judge_client.calls] == [judge_text, judge_text]
    metas = [m for _, m in judge_client.calls]
    assert {(m.prompt_name, m.prompt_version) for m in metas} == {("eval_judge", judge.version)}
    assert {m.model.version for m in metas if m.model} == {1} and all(m.model for m in metas)
    async with session_factory() as s:
        judged = list((await s.scalars(select(LlmUsageEvent).where(
            LlmUsageEvent.correlation_id == row.id,
            LlmUsageEvent.source == "eval_judge"))).all())
    assert len(judged) == 2 and {r.user_id for r in judged} == {admin}


# --------------------------------------------------------------------------
# FOG: three ground-truth Reports; the draft swaps two concepts
# --------------------------------------------------------------------------

_FOG_SCHEMA = {
    "modules": [{
        "module_id": "profit_and_loss", "statement": "profit_and_loss",
        "retrieval_units": [{"unit_id": "RU_SEG", "fields": [
            {"tag": "SEGA", "field_name": "Segment A revenue", "origin": "extracted"},
            {"tag": "SEGB", "field_name": "Segment B revenue", "origin": "extracted"},
        ]}],
    }]
}


def _fog_objects(doc_id: str, labels: tuple[str, str] = ("Segment revenue",) * 2
                 ) -> dict[str, object]:
    return {"schema_version": 6, "doc_id": doc_id, "bases": {"consolidated": {
        "statements": [{"id": "st:consolidated:profit_and_loss",
                        "statement": "profit_and_loss"}],
        "notes": [],
        "line_items": [
            {"id": "li:s0", "parent": "st:consolidated:profit_and_loss", "origin": "face",
             "label": labels[0], "current": 100.0},
            {"id": "li:s1", "parent": "st:consolidated:profit_and_loss", "origin": "face",
             "label": labels[1], "current": 200.0},
        ],
        "edges": [],
    }}, "diagnostics": {}}


class SidedExtractor:
    """Maps both rows right on live and swaps them on the draft side (a draft
    prompt, or a draft model config's deployment)."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, object]] = []

    def extract(self, *, system: str, user: str, meta: object = None) -> ExtractResult:
        model = getattr(meta, "model", None)
        draft = system == DRAFT_FOG or getattr(model, "deployment", None) == DRAFT_DEPLOYMENT
        self.calls.append(("draft" if draft else "live", meta))
        return ExtractResult(
            data={"1": "SEGB", "2": "SEGA"} if draft else {"1": "SEGA", "2": "SEGB"},
            usage=LlmCallUsage(model="gpt-test", input_tokens=50, output_tokens=5,
                               duration_ms=1))


async def _fog_reports(session_factory, store, root: Path,  # type: ignore[no-untyped-def]
                      labels: tuple[str, str] | None = None
                      ) -> tuple[Path, dict[str, str], dict[str, str]]:
    """Three processed Reports (their `fog_objects` AND a live `fog_mapping`
    artifact), ground truth for each, and an empty benchmark beside it.
    Returns (benchmark dir, issuer -> doc_key, issuer -> doc_id)."""
    gt = root / "groundtruth"
    benchmark = gt / "benchmark" / "v0"
    benchmark.mkdir(parents=True)
    tag = uuid.uuid4().hex[:8]
    doc_keys, doc_ids = {}, {}
    for issuer in ISSUERS:
        doc_key, doc_id = f"{issuer.lower()}-eval-{tag}", str(uuid.uuid4())
        async with session_factory() as s:
            s.add(Document(id=doc_id, doc_key=doc_key, version=1))
            await s.flush()
            await put_artifact(s, store, doc_id, "fog_objects",
                               _fog_objects(doc_id, labels) if labels else _fog_objects(doc_id))
            await put_artifact(s, store, doc_id, "fog_mapping", {"live": True})
            await s.commit()
        doc_keys[issuer], doc_ids[issuer] = doc_key, doc_id
        (gt / f"{issuer}-FY2025-26-consolidated-profit_and_loss.json").write_text(json.dumps({
            "issuer": issuer, "fiscal_year": "FY2025-26", "basis": "consolidated",
            "statement": "profit_and_loss", "values": {"SEGA": 100, "SEGB": 200},
            "not_reported": []}), encoding="utf-8")
    return benchmark, doc_keys, doc_ids


async def _fog_prompt_draft(session_factory) -> str:  # type: ignore[no-untyped-def]
    async with session_factory() as s:
        draft = await LlmRegistryRepository(s).create_prompt_draft(
            "fog_mapping", DRAFT_FOG, origin="screen", user_id=None, note=None)
        await s.commit()
        return draft.id


async def _fog_model_draft(session_factory) -> str:  # type: ignore[no-untyped-def]
    async with session_factory() as s:
        draft = await LlmRegistryRepository(s).create_model_draft(
            Operation.FOG_MAPPING.value, deployment=DRAFT_DEPLOYMENT, model="gpt-draft",
            temperature=0.0, prices=(Decimal("1"), Decimal("4")), user_id=None, note=None)
        await s.commit()
        return draft.id


async def _live_state(session_factory, store, doc_ids: Mapping[str, str]  # type: ignore[no-untyped-def]
                      ) -> tuple[int, dict[str, str | None], int]:
    async with session_factory() as s:
        stage_runs = (await s.execute(select(func.count()).select_from(StageRun).where(
            StageRun.doc_id.in_(list(doc_ids.values())),
            StageRun.stage_name == "fog_mapping"))).scalar_one()
        keys = {}
        for issuer, doc_id in doc_ids.items():
            run = await RegistryRepository(s).latest_completed_run(doc_id, "fog_mapping")
            keys[issuer] = run.artifact_key if run else None
        facts = (await s.execute(text("SELECT count(*) FROM financial_fact"))).scalar_one()
    return int(stage_runs), keys, int(facts)


async def test_eval_writes_nothing_live(
    session_factory, store, make_runtime, admin, registry, tmp_path
) -> None:
    # FOG: the draft's mapping lives only under eval keys.
    benchmark, doc_keys, doc_ids = await _fog_reports(session_factory, store, tmp_path / "fog")
    before = await _live_state(session_factory, store, doc_ids)
    started = await _start(session_factory, await _fog_prompt_draft(session_factory),
                           "prompt", admin, benchmark)
    assert started.plan["kind"] == "fog" and started.plan["items"] == list(ISSUERS)
    extractor = SidedExtractor()
    await run_eval(started.id, _services(
        session_factory, store, registry, benchmark, extractor=extractor,
        schema=_FOG_SCHEMA, fog_reports=doc_keys))
    row = await _eval_row(session_factory, started.id)
    assert row.status == "failed", row.error
    assert row.verdict is not None and len(row.verdict["regressed_items"]) == 6
    assert {side for side, _ in extractor.calls} == {"live", "draft"}
    assert await _live_state(session_factory, store, doc_ids) == before
    for side in ("live", "draft"):
        keys = row.scores[side]["artifact_keys"]
        assert set(keys) == set(ISSUERS)
        assert all(k.startswith(f"eval/{row.id}/") for k in keys.values())
        assert all([await store.exists(k) for k in keys.values()])
    async with session_factory() as s:
        fog_rows = list((await s.scalars(select(LlmUsageEvent).where(
            LlmUsageEvent.correlation_id == row.id))).all())
    assert fog_rows and {r.source for r in fog_rows} == {"eval_fog_mapping"}
    assert {r.user_id for r in fog_rows} == {admin}
    assert all(r.stage_run_id is None for r in fog_rows)

    # S1, through the job runner: a run that TRIES to write -- add a Field,
    # run an extraction, write a report -- is refused every write, records no
    # Research session, bills only `eval_` sources and is the admin's.
    acme = await seed_acme(session_factory, store)
    s1_benchmark = _s1_benchmark(tmp_path / "s1", acme,
                                 await _acme_doc_key(session_factory, acme), items=1)
    runtime = make_runtime(_writing_agent(sides=2), registry=registry,
                           graphs={SUPERVISOR_GRAPH: SupervisorGraph()})
    dispatcher = Dispatcher(session_factory, runtime)
    s1 = await _start(session_factory, await _synthesize_draft(session_factory), "prompt",
                      admin, s1_benchmark)
    assert s1.api_job_id
    tables = await _live_rows(session_factory)
    await execute_job(s1.api_job_id, job_services(
        session_factory, store, llm_eval=_services(session_factory, store, registry,
                                                   s1_benchmark, publish=dispatcher)))
    assert await _live_rows(session_factory) == tables
    async with session_factory() as s:
        job = await JobRepository(s).get(s1.api_job_id)
        assert job is not None and job.status == "succeeded", job.error if job else None
        runs = list((await s.scalars(select(AgentRunRow).where(
            AgentRunRow.id.in_(dispatcher.runs)))).all())
        ledger = list((await s.scalars(select(LlmUsageEvent).where(
            LlmUsageEvent.agent_run_id.in_(dispatcher.runs)))).all())
        writes = [i for r in dispatcher.runs
                  for i in await AgentRunRepository(s).invocations(r)
                  if i.tool in ("add_extraction_field", "run_extraction")]
    assert len(runs) == 2 and {r.user_id for r in runs} == {admin}
    assert all(r.research_session_id is None for r in runs)
    assert sorted(i.tool for i in writes) == ["add_extraction_field"] * 2 \
        + ["run_extraction"] * 2
    for i in writes:
        assert i.status == "failed" and i.result == {"error": eval_refusal(i.tool)}, i.result
    assert ledger and all(r.source.startswith("eval_") for r in ledger), \
        sorted({r.source for r in ledger})
    assert {r.user_id for r in ledger} == {admin}
    assert (await _eval_row(session_factory, s1.id)).cost_inr is not None


_LIVE_TABLES = ("research_session", "research_finding", "research_report", "extraction_run",
                "field_read", "extraction_schema", "extraction_schema_version")


async def _live_rows(session_factory) -> dict[str, int]:  # type: ignore[no-untyped-def]
    async with session_factory() as s:
        return {t: int((await s.execute(text(f"SELECT count(*) FROM {t}"))).scalar_one())
                for t in _LIVE_TABLES}


def _writing_agent(*, sides: int) -> RoleAgent:
    """An investigation whose plan adds a Field, runs an extraction and asks
    for a report -- every write an Agent run can make."""
    understand = reply({"intent": "investigation", "company_names": [],
                        "fiscal_years": [], "basis": "consolidated"})
    plan = reply({"tasks": [
        {"key": "t1", "specialist": "extraction",
         "description": "Add Capital expenditure and extract it"},
        {"key": "t2", "specialist": "reporting", "depends_on": ["t1"],
         "description": "Write a short financial analysis",
         "report_kind": "financial_analysis"}]})
    extraction = [
        call("add_extraction_field", schema_id="schema1", field_name="Capital expenditure",
             tag="CAPEXP", group="pl"),
        call("run_extraction", call_id="c2", schema_id="schema1", report_ids=["report1"],
             field_ids=["CAPEXP"]),
        reply({"summary": "Could not extract", "claims": [
            {"text": "Capital expenditure could not be extracted", "kind": "qualitative",
             "evidence_ids": []}]})]
    verify = reply({"verdicts": [{"claim_id": "t1.1", "verdict": "unsupported"}]})
    return RoleAgent({"understand": [understand] * sides, "plan": [plan] * sides,
                      "extraction": extraction * sides, "verify": [verify] * sides,
                      "synthesize": [say("No verified figure.")] * sides,
                      "reporting": []})


async def test_eval_records_versions_on_both_sides(
    session_factory, store, admin, registry, tmp_path
) -> None:
    benchmark, doc_keys, _doc_ids = await _fog_reports(session_factory, store, tmp_path)
    draft_id = await _fog_model_draft(session_factory)
    started = await _start(session_factory, draft_id, "model", admin, benchmark)
    await run_eval(started.id, _services(
        session_factory, store, registry, benchmark, extractor=SidedExtractor(),
        schema=_FOG_SCHEMA, fog_reports=doc_keys))

    row = await _eval_row(session_factory, started.id)
    assert row.status == "failed" and row.verdict is not None
    v = row.versions
    assert v["operation"] == Operation.FOG_MAPPING.value
    assert v["code_revision"] == "test-revision"
    assert v["live"]["prompts"] == {"fog_mapping": 0}
    assert v["live"]["models"] == {"fog.mapping": 1}
    assert v["draft"]["prompts"] == {"fog_mapping": 0}
    assert v["draft"]["models"] == {"fog.mapping": 2}
    # What Task 4.3's staleness check compares: live's versions, flat.
    assert v["live_versions"] == {"prompt:fog_mapping": 0, "model:fog.mapping": 1}
    assert isinstance(v["draft_fingerprint"], str) and v["draft_fingerprint"]
    # A different draft config is a different fingerprint.
    async with session_factory() as s:
        await LlmRegistryRepository(s).create_model_draft(
            Operation.FOG_MAPPING.value, deployment=DRAFT_DEPLOYMENT, model="gpt-draft",
            temperature=0.5, prices=(Decimal("1"), Decimal("4")), user_id=None, note=None)
        await s.commit()
    again = await _start(session_factory, draft_id, "model", admin, benchmark)
    await run_eval(again.id, _services(
        session_factory, store, registry, benchmark, extractor=SidedExtractor(),
        schema=_FOG_SCHEMA, fog_reports=doc_keys))
    assert (await _eval_row(session_factory, again.id)).versions["draft_fingerprint"] \
        != v["draft_fingerprint"]


async def test_eval_refuses_a_degraded_live_side(
    session_factory, store, admin, registry, tmp_path, monkeypatch
) -> None:
    benchmark, doc_keys, _doc_ids = await _fog_reports(session_factory, store, tmp_path)
    started = await _start(session_factory, await _fog_prompt_draft(session_factory),
                           "prompt", admin, benchmark)
    live = await registry.pin()

    async def degraded() -> object:
        from dataclasses import replace
        return replace(live, source="stale_cache")

    monkeypatch.setattr(registry, "pin", degraded)
    extractor = SidedExtractor()
    await run_eval(started.id, _services(
        session_factory, store, registry, benchmark, extractor=extractor,
        schema=_FOG_SCHEMA, fog_reports=doc_keys))
    row = await _eval_row(session_factory, started.id)
    assert row.status == "failed" and row.verdict is None
    assert row.error == "live side degraded"
    assert extractor.calls == []
    async with session_factory() as s:
        audits = list((await s.scalars(select(AuditEventRow).where(
            AuditEventRow.subject_id == row.draft_row_id).order_by(
                AuditEventRow.occurred_at))).all())
    mine = [a for a in audits if a.details.get("eval_run_id") == row.id]
    assert [a.action for a in mine] == ["llm_registry.eval_started",
                                        "llm_registry.eval_finished"]
    assert mine[0].user_id == admin and mine[0].actor_kind == "user"
    assert mine[1].details["status"] == "failed"
    assert mine[1].details["error"] == "live side degraded"


async def test_override_registry_errors_reject_the_run(
    session_factory, make_runtime, user_id, registry
) -> None:
    """Carried from R2: a registry read that fails while pinning a run's
    overrides fails the run with a reason (RunRejected), never escapes the
    claim."""
    async with session_factory() as s:
        draft = await LlmRegistryRepository(s).create_prompt_draft(
            "ask", "A DRAFT ask prompt.", origin="screen", user_id=None, note=None)
        job = await JobRepository(s).create(job_id=str(uuid.uuid4()), user_id=user_id,
                                            kind="llm_eval", params={"child": True},
                                            correlation_id=str(uuid.uuid4()))
        await s.commit()

    async def unreadable(_overrides: Overrides) -> object:
        raise OSError("registry database unreachable")

    registry.pin_with_overrides = unreadable  # type: ignore[method-assign]
    runtime = make_runtime(None, registry=registry)
    run_id = await submit_run(
        session_factory, user_id, "What was revenue?", api_job_id=job.id,
        params={"llm_overrides": {"prompt_ids": {"ask": draft.id}, "model_ids": {}}})
    assert await runtime.execute(run_id, 1) == "failed"
    async with session_factory() as s:
        run = await AgentRunRepository(s).get(run_id)
    assert run is not None and run.error is not None
    assert "registry" in run.error and "OSError" in run.error


# --------------------------------------------------------------------------
# Waiting, failures and redelivery
# --------------------------------------------------------------------------


async def test_a_child_that_never_finishes_is_cancelled_and_fails_the_eval(
    session_factory, store, admin, registry, tmp_path
) -> None:
    acme = await seed_acme(session_factory, store)
    benchmark = _s1_benchmark(tmp_path, acme, await _acme_doc_key(session_factory, acme))
    started = await _start(session_factory, await _synthesize_draft(session_factory),
                           "prompt", admin, benchmark)
    # Nobody executes the runs: the bounded wait gives up.
    await run_eval(started.id, _services(session_factory, store, registry, benchmark,
                                         publish=None, poll_interval=0.02,
                                         child_timeout_seconds=0.3))
    row = await _eval_row(session_factory, started.id)
    assert row.status == "failed" and row.verdict is None
    assert row.error == ("timed out after 0.3s waiting for the runs of item "
                         "fact_lookup:acme:revenue:1")
    assert row.cost_inr is not None  # a failure records its spend too
    async with session_factory() as s:
        runs = list((await s.execute(text(
            "SELECT r.status FROM agent_run r JOIN api_job j ON j.id = r.api_job_id "
            "WHERE j.kind = 'llm_eval' AND j.params->>'eval_id' = :e"),
            {"e": row.id})).scalars())
    assert sorted(runs) == ["cancelled", "cancelled"]  # only item 1 was ever submitted


async def test_a_failed_draft_run_is_a_regression_not_a_crash(
    session_factory, store, make_runtime, admin, registry, tmp_path
) -> None:
    acme = await seed_acme(session_factory, store)
    benchmark = _s1_benchmark(tmp_path, acme, await _acme_doc_key(session_factory, acme))
    draft_calls: list[int] = []

    def synthesize(messages: list[dict[str, object]]):  # type: ignore[no-untyped-def]
        if messages[0]["content"] == DRAFT_SYNTHESIZE:
            draft_calls.append(1)
            if len(draft_calls) == 2:  # item 2's draft run crashes
                raise RuntimeError("the draft broke the model call")
        return say("Revenue was ₹2,67,021 crore [1].")

    understand = reply({"intent": "lookup", "company_names": [acme.name],
                        "fiscal_years": ["FY2025-26"], "basis": "consolidated"})
    research = [call("get_financial_fact", concept="RFOGRS", fiscal_year="FY2025-26"),
                reply({"summary": "found", "claims": [_revenue(acme)]})]
    agent = RoleAgent({"understand": [understand] * 4, "research": research * 4,
                       "synthesize": [synthesize] * 4})
    runtime = make_runtime(agent, registry=registry,
                           graphs={SUPERVISOR_GRAPH: SupervisorGraph()})
    started = await _start(session_factory, await _synthesize_draft(session_factory),
                           "prompt", admin, benchmark)
    await run_eval(started.id, _services(session_factory, store, registry, benchmark,
                                         publish=Dispatcher(session_factory, runtime)))
    row = await _eval_row(session_factory, started.id)
    assert row.status == "failed" and row.error is None
    assert row.verdict is not None
    assert row.verdict["regressed_items"] == ["fact_lookup:acme:revenue:2"]
    assert row.scores["draft"]["per_kind"]["fact_lookup"]["failed"] == 1
    assert row.scores["live"]["items"] == {"fact_lookup:acme:revenue:1": True,
                                           "fact_lookup:acme:revenue:2": True}


async def test_a_redelivered_eval_reuses_its_item_runs(
    session_factory, store, make_runtime, admin, registry, tmp_path
) -> None:
    acme = await seed_acme(session_factory, store)
    benchmark = _s1_benchmark(tmp_path, acme, await _acme_doc_key(session_factory, acme))
    runtime = make_runtime(_s1_agent(acme), registry=registry,
                           graphs={SUPERVISOR_GRAPH: SupervisorGraph()})
    first = Dispatcher(session_factory, runtime)
    started = await _start(session_factory, await _synthesize_draft(session_factory),
                           "prompt", admin, benchmark)
    await run_eval(started.id, _services(session_factory, store, registry, benchmark,
                                         publish=first))
    verdict = (await _eval_row(session_factory, started.id)).verdict
    assert len(first.runs) == 4
    # A redelivery of a job its lost worker left `running`: every item side
    # has its child run already, so nothing is submitted (or paid) again.
    async with session_factory() as s:
        row = await s.get(LlmEvalRun, started.id)
        assert row is not None
        row.status = "running"
        await s.commit()
    again = Dispatcher(session_factory, runtime)
    await run_eval(started.id, _services(session_factory, store, registry, benchmark,
                                         publish=again))
    row = await _eval_row(session_factory, started.id)
    assert again.runs == [] and row.status == "failed" and row.verdict == verdict
    assert set(row.scores["runs"]["fact_lookup:acme:revenue:1"].values()) <= set(first.runs)


async def test_a_lost_lease_stops_the_eval_without_writing(
    session_factory, store, admin, registry, tmp_path
) -> None:
    from fdi.modules.jobs import LeaseKeeper

    benchmark, doc_keys, _doc_ids = await _fog_reports(session_factory, store, tmp_path)
    started = await _start(session_factory, await _fog_prompt_draft(session_factory),
                           "prompt", admin, benchmark)

    async def renew() -> None:
        return None

    lease = LeaseKeeper(renew, interval=60.0)
    lease.lost = True  # another worker holds the job now
    extractor = SidedExtractor()
    await run_eval(started.id, _services(session_factory, store, registry, benchmark,
                                         extractor=extractor, schema=_FOG_SCHEMA,
                                         fog_reports=doc_keys), lease=lease)
    row = await _eval_row(session_factory, started.id)
    assert row.status == "running" and row.verdict is None and row.error is None
    assert extractor.calls == []


# --------------------------------------------------------------------------
# R4 final review: the draft must be exercised; cap-aware; one at a time
# --------------------------------------------------------------------------


async def _plan_draft(session_factory) -> str:  # type: ignore[no-untyped-def]
    from fdi.modules.agents.prompts import PLAN

    async with session_factory() as s:
        draft = await LlmRegistryRepository(s).create_prompt_draft(
            "plan", PLAN.text + "\nEval job test: a draft plan prompt.", origin="screen",
            user_id=None, note=None)
        await s.commit()
        return draft.id


async def test_a_draft_its_items_never_call_fails_the_eval(
    session_factory, store, make_runtime, admin, registry, tmp_path
) -> None:
    """A lookup never plans: an eval of a `plan` draft over lookups compares
    live with live. It must fail, never "pass"."""
    acme = await seed_acme(session_factory, store)
    benchmark = _s1_benchmark(tmp_path, acme, await _acme_doc_key(session_factory, acme),
                              items=1)
    runtime = make_runtime(_s1_agent(acme), registry=registry,
                           graphs={SUPERVISOR_GRAPH: SupervisorGraph()})
    dispatcher = Dispatcher(session_factory, runtime)
    started = await _start(session_factory, await _plan_draft(session_factory), "prompt",
                           admin, benchmark)
    await run_eval(started.id, _services(session_factory, store, registry, benchmark,
                                         publish=dispatcher))
    row = await _eval_row(session_factory, started.id)
    assert len(dispatcher.runs) == 2  # both sides ran...
    assert (row.status, row.verdict, row.error) == ("failed", None, NEVER_EXERCISED)


async def test_a_fog_eval_whose_stage_never_calls_the_model_fails(
    session_factory, store, admin, registry, tmp_path
) -> None:
    """Task 5.0 (1): the free tiers map every row (the labels match the
    schema's fields), so the stage body never calls the model on either side
    and the draft prompt is never sent. A pin carrying the draft proves
    nothing: the ledger must show a call made with it."""
    benchmark, doc_keys, _doc_ids = await _fog_reports(
        session_factory, store, tmp_path, labels=("Segment A revenue", "Segment B revenue"))
    started = await _start(session_factory, await _fog_prompt_draft(session_factory), "prompt",
                           admin, benchmark)
    extractor = SidedExtractor()
    await run_eval(started.id, _services(session_factory, store, registry, benchmark,
                                         extractor=extractor, schema=_FOG_SCHEMA,
                                         fog_reports=doc_keys))
    row = await _eval_row(session_factory, started.id)
    assert extractor.calls == []
    assert (row.status, row.verdict, row.error) == ("failed", None, NEVER_EXERCISED)


async def test_an_eval_over_the_admins_remaining_cap_is_refused(
    session_factory, store, admin, registry, tmp_path, monkeypatch
) -> None:
    benchmark, _doc_keys, _doc_ids = await _fog_reports(session_factory, store, tmp_path)

    async def dear(*_a: object, **_k: object) -> RecentCosts:
        return RecentCosts([1_000.0])  # INR per Report mapped: 3 x 2 x 1000 = 6000

    monkeypatch.setattr(llm_eval_start, "recent_costs", dear)
    draft = await _fog_prompt_draft(session_factory)
    async with session_factory() as s:
        with pytest.raises(EvalRejected) as err:
            await start_eval(s, draft_row_id=draft, kind="prompt", include_judge=False,
                             user_id=admin, benchmark_dir=benchmark)
        await s.rollback()
    message = str(err.value)
    assert "INR 6000.00" in message and "INR 500.00 left" in message, message


async def test_a_run_the_spend_cap_cut_short_fails_the_eval_and_records_its_cost(
    session_factory, store, make_runtime, admin, registry, tmp_path
) -> None:
    acme = await seed_acme(session_factory, store)
    benchmark = _s1_benchmark(tmp_path, acme, await _acme_doc_key(session_factory, acme),
                              items=1)
    runtime = make_runtime(_s1_agent(acme), registry=registry,
                           graphs={SUPERVISOR_GRAPH: SupervisorGraph()})

    class CapDispatcher(Dispatcher):
        """The worker, plus the cap: the draft's run is cut short by it."""

        async def __call__(self, outbox_ids: Sequence[str]) -> None:
            await super().__call__(outbox_ids)
            async with self._sessions() as s:
                await s.execute(text(
                    "UPDATE agent_run SET stop_reason = 'daily_spend_cap', "
                    "status = 'completed_partial' WHERE id = :id"), {"id": self.runs[-1]})
                await s.commit()

    started = await _start(session_factory, await _synthesize_draft(session_factory),
                           "prompt", admin, benchmark)
    await run_eval(started.id, _services(session_factory, store, registry, benchmark,
                                         publish=CapDispatcher(session_factory, runtime)))
    row = await _eval_row(session_factory, started.id)
    assert (row.status, row.verdict, row.error) == ("failed", None, SPEND_CAP_REACHED)
    assert row.cost_inr is not None and row.cost_inr > 0  # both runs billed


async def test_evals_run_one_at_a_time(
    session_factory, store, admin, registry, tmp_path
) -> None:
    benchmark, _doc_keys, _doc_ids = await _fog_reports(session_factory, store, tmp_path)
    first = await _start(session_factory, await _fog_prompt_draft(session_factory), "prompt",
                         admin, benchmark)
    model_draft = await _fog_model_draft(session_factory)
    async with session_factory() as s:
        with pytest.raises(EvalRejected, match="another eval is still running"):
            await start_eval(s, draft_row_id=model_draft, kind="model", include_judge=False,
                             user_id=admin, benchmark_dir=benchmark)
        await s.rollback()
    # One older than the overall deadline is dead: it no longer blocks.
    async with session_factory() as s:
        await s.execute(text("UPDATE llm_eval_run SET created_at = now() - interval '5 hours' "
                             "WHERE id = :id"), {"id": first.id})
        await s.commit()
    second = await _start(session_factory, model_draft, "model", admin, benchmark)
    assert second.status == "queued"
    # ...and it is reaped: marked failed, never left looking queued (Task 5.0 (6)).
    dead = await _eval_row(session_factory, first.id)
    assert (dead.status, dead.error) == ("failed", ABANDONED)
    assert dead.finished_at is not None
    async with session_factory() as s:
        audits = list((await s.scalars(select(AuditEventRow).where(
            AuditEventRow.action == "llm_registry.eval_finished",
            AuditEventRow.details["eval_run_id"].astext == first.id))).all())
    assert len(audits) == 1


async def test_an_eval_past_its_deadline_fails(
    session_factory, store, admin, registry, tmp_path
) -> None:
    benchmark, doc_keys, _doc_ids = await _fog_reports(session_factory, store, tmp_path)
    started = await _start(session_factory, await _fog_prompt_draft(session_factory), "prompt",
                           admin, benchmark)
    async with session_factory() as s:
        await s.execute(text("UPDATE llm_eval_run SET created_at = now() - interval '5 hours' "
                             "WHERE id = :id"), {"id": started.id})
        await s.commit()
    extractor = SidedExtractor()
    # One deadline (Task 5.0 (4)): the worker's is `start_eval`'s, not a test knob.
    await run_eval(started.id, _services(session_factory, store, registry, benchmark,
                                         extractor=extractor, schema=_FOG_SCHEMA,
                                         fog_reports=doc_keys))
    row = await _eval_row(session_factory, started.id)
    assert (row.status, row.error) == (
        "failed", f"the eval ran past its {EVAL_DEADLINE_SECONDS:g}s deadline")
    assert extractor.calls == []


async def test_only_an_admin_may_start_an_eval(session_factory, user_id, registry,
                                               tmp_path) -> None:
    draft = await _synthesize_draft(session_factory)
    async with session_factory() as s:
        with pytest.raises(NotAdmin):
            await start_eval(s, draft_row_id=draft, kind="prompt", include_judge=False,
                             user_id=user_id, benchmark_dir=tmp_path)
        await s.rollback()
