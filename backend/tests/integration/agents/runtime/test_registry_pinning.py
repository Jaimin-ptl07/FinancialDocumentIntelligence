"""Agent runs pin their prompt and model versions at claim (registry R2,
#118; spec docs/superpowers/specs/2026-12-02-prompt-model-registry-design.md
sec 5.2): the pin is stored in `agent_run.versions` as soon as the run is
claimed, a resume re-pins from that record (never to what is live now), an
approval affects only runs that start after it, and eval overrides are
honoured only for `llm_eval` jobs.

The registry tables are shared with other modules (the seed tests wipe
them), so each test seeds what it needs itself."""

import asyncio
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from decimal import Decimal

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import BaseModel
from sqlalchemy import delete, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from fdi.core.config import get_settings
from fdi.infrastructure.llm.model_policy import ModelCallPolicy, effective_model
from fdi.modules.agents.domain.responses import AgentResponse
from fdi.modules.agents.domain.runtime import WriteClass
from fdi.modules.agents.prompts import RESEARCH
from fdi.modules.agents.repositories.runs import AgentRunRepository
from fdi.modules.agents.runtime import runs as agent_runs
from fdi.modules.agents.runtime.ask import ASK_PROMPT
from fdi.modules.agents.runtime.runs import AgentRunService
from fdi.modules.agents.tools.registry import RegisteredTool, ToolEnv, ToolResult
from fdi.modules.extraction.services.schemas import SchemaService
from fdi.modules.jobs import JobRepository
from fdi.modules.llmops.models import ModelConfigRow, PromptVersionRow
from fdi.modules.llmops.repository import LlmRegistryRepository
from fdi.modules.llmops.services.resolver import (
    LlmRegistry,
    PinnedVersions,
    fallback_versions,
)
from fdi.modules.llmops.services.seed import seed_registry
from fdi.modules.research.graphs import AskGraph
from fdi.modules.research.supervisor.graph import SupervisorGraph
from fdi.modules.research.supervisor.state import SUPERVISOR_GRAPH
from fdi.modules.research.tools.specialists import agent_registry
from fdi.modules.retrieval.ports.embeddings import FakeEmbeddingClient
from fdi.modules.retrieval.ports.vector import FakeVectorStore
from fdi.observability import tracing
from fdi.shared.llm.call import Operation
from fdi.workers.composition import ALL_PROMPTS
from tests.integration.agents.runtime.conftest import (
    BIG_BUDGET,
    RecordingAgent,
    event_types,
    make_stale,
    run_row,
)
from tests.integration.agents.runtime.supervisor_support import (
    Acme,
    RoleAgent,
    call,
    reply,
    seed_acme,
)
from tests.integration.agents.runtime.supervisor_support import text as say
from tests.integration.extraction_support import AnsweringClient, indexed_report

pytestmark = pytest.mark.integration

NEW_RESEARCH = RESEARCH.text + "\nRegistry pinning test: a newer research prompt."
NEW_DEPLOYMENT, NEW_MODEL = "gpt-next-deployment", "gpt-next"


@pytest.fixture
def spans() -> Iterator[InMemorySpanExporter]:
    exporter = InMemorySpanExporter()
    tracing.reset_tracing()
    tracing.configure_tracing(service="test", sample_ratio=1.0, exporter=exporter)
    yield exporter
    tracing.reset_tracing()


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


@pytest.fixture
def registry(session_factory, seeded) -> LlmRegistry:  # type: ignore[no-untyped-def]
    # No cache: every pin reads what is live now, so only the pin a run
    # stored can keep it on its old versions.
    return LlmRegistry(session_factory, refresh_seconds=0.0,
                       fallback=fallback_versions(get_settings(), ALL_PROMPTS))


@pytest.fixture
async def acme(session_factory, store) -> Acme:  # type: ignore[no-untyped-def]
    return await seed_acme(session_factory, store)


class PolicyModel:
    """The scripted model behind the real model-call policy, described as the
    Azure client describes a call (the pinned config's model, else its own),
    so every call is a `model.call` span."""

    def __init__(self, inner: RoleAgent) -> None:
        self.inner = inner
        self.policy = ModelCallPolicy(max_attempts=1, sleep=lambda _s: None)

    def complete(self, messages, tools, *, meta=None, require_tool=False):  # type: ignore[no-untyped-def]
        _deployment, model, _temperature = effective_model(
            meta, deployment="gpt-test", model="gpt-test")
        resp, _info = self.policy.call(
            lambda: self.inner.complete(messages, tools, meta=meta, require_tool=require_tool),
            meta=meta, model=model, source="agent")
        return resp


class _FlagArgs(BaseModel):
    note: str


async def _flag(_args: BaseModel, _env: ToolEnv) -> ToolResult:
    return ToolResult({"flagged": True})


def _tools_with_a_consequential_one():  # type: ignore[no-untyped-def]
    reg = agent_registry()
    reg.register(RegisteredTool(
        name="flag_figure", description="Flag a figure for review.", args=_FlagArgs,
        write_class=WriteClass.CONSEQUENTIAL_WRITE, allowed=frozenset({"research"}),
        run=_flag))
    return reg


def _revenue(acme: Acme) -> dict[str, object]:
    return {"text": "Revenue from operations was ₹2,67,021 crore in FY2025-26",
            "kind": "figure", "evidence_ids": [acme.fact("RFOGRS")], "concept": "RFOGRS",
            "fiscal_year": "FY2025-26", "basis": "consolidated", "value": "2,67,021",
            "unit": "crore"}


def _script(acme: Acme, *first: AgentResponse) -> dict[str, list[object]]:
    return {
        "understand": [reply({"intent": "lookup", "company_names": [acme.name],
                              "fiscal_years": ["FY2025-26"]})],
        "research": [*first,
                     call("get_financial_fact", call_id="c2", concept="RFOGRS",
                          fiscal_year="FY2025-26"),
                     reply({"claims": [_revenue(acme)]})],
        "synthesize": [say("Revenue was ₹2,67,021 crore [1].")],
    }


async def _submit(session_factory, user_id: str, question: str, *,  # type: ignore[no-untyped-def]
                  spec=None, params=None, api_job_id: str | None = None) -> str:
    async with session_factory() as s:
        submitted = await AgentRunService.submit(
            s, spec or SupervisorGraph(), user_id=user_id, request=question,
            params=params or {}, base_budget=BIG_BUDGET, correlation_id=str(uuid.uuid4()),
            api_job_id=api_job_id)
        await s.commit()
    return submitted.run_id


async def _new_live_prompt(session_factory, name: str, text: str) -> int:  # type: ignore[no-untyped-def]
    async with session_factory() as s:
        repo = LlmRegistryRepository(s)
        draft = await repo.create_prompt_draft(name, text, origin="screen", user_id=None,
                                               note=None)
        await repo.make_live("prompt", draft.id, user_id=None, eval_run_id=None)
        await s.commit()
        return draft.version


async def _new_live_model(session_factory, op: Operation) -> int:  # type: ignore[no-untyped-def]
    async with session_factory() as s:
        repo = LlmRegistryRepository(s)
        draft = await repo.create_model_draft(
            op.value, deployment=NEW_DEPLOYMENT, model=NEW_MODEL, temperature=0.0,
            prices=(Decimal("1"), Decimal("4")), user_id=None, note=None)
        await repo.make_live("model", draft.id, user_id=None, eval_run_id=None)
        await s.commit()
        return draft.version


async def _live_version(session_factory, name: str) -> int:  # type: ignore[no-untyped-def]
    async with session_factory() as s:
        return (await LlmRegistryRepository(s).live_prompts())[name].version


def _research_turns(spans: InMemorySpanExporter) -> list[dict[str, object]]:
    return [dict(s.attributes or {}) for s in spans.get_finished_spans()
            if s.name == "model.call"
            and (s.attributes or {}).get("fdi.operation") == Operation.RESEARCH_TURN.value]


async def test_run_keeps_its_versions_across_a_mid_run_approval(
    session_factory, make_runtime, user_id, acme, registry, spans
) -> None:
    old = await _live_version(session_factory, "research")
    agent = RoleAgent(_script(acme, call("flag_figure", note="check revenue")))
    runtime = make_runtime(PolicyModel(agent), registry=registry,
                           graphs={SUPERVISOR_GRAPH:
                                   SupervisorGraph(_tools_with_a_consequential_one())})
    run_id = await _submit(session_factory, user_id, "ACME revenue FY2025-26?")
    assert await runtime.execute(run_id, 1) == "awaiting_approval"
    # The pin is stored at claim, before the run finishes.
    parked = await run_row(session_factory, run_id)
    assert parked.versions["prompts"]["research"] == old
    assert parked.versions["graph"] == SUPERVISOR_GRAPH

    # While the run waits on a person, a new research version goes live.
    new = await _new_live_prompt(session_factory, "research", NEW_RESEARCH)
    assert new != old
    async with session_factory() as s:
        (approval,) = await AgentRunRepository(s).approvals(run_id)
        await AgentRunService.decide_approval(s, run_id, approval.id, user_id=user_id,
                                              approve=True)
        await s.commit()
    assert await runtime.execute(run_id, 2) == "completed"

    turns = _research_turns(spans)
    assert len(turns) == 3, turns  # one before the pause, two after it
    assert {t["fdi.prompt.version"] for t in turns} == {old}
    sent = [m[0]["content"] for r, m, _ in agent.calls if r == "research"]
    assert sent and all(c == RESEARCH.text for c in sent)
    run = await run_row(session_factory, run_id)
    assert run.versions["prompts"]["research"] == old
    assert run.versions["graph"] == SUPERVISOR_GRAPH


async def test_new_run_uses_new_live_version_and_model(
    session_factory, make_runtime, user_id, acme, registry, spans
) -> None:
    new = await _new_live_prompt(session_factory, "research", NEW_RESEARCH)
    model_version = await _new_live_model(session_factory, Operation.RESEARCH_TURN)
    agent = RoleAgent(_script(acme))
    runtime = make_runtime(PolicyModel(agent), registry=registry,
                           graphs={SUPERVISOR_GRAPH: SupervisorGraph()})
    run_id = await _submit(session_factory, user_id, "ACME revenue FY2025-26?")
    assert await runtime.execute(run_id, 1) == "completed"

    turns = _research_turns(spans)
    assert turns
    assert {t["fdi.prompt.version"] for t in turns} == {new}
    assert {t["gen_ai.request.model"] for t in turns} == {NEW_MODEL}
    assert {t["fdi.model_config.version"] for t in turns} == {model_version}
    research = [m for r, m in agent.metas if r == "research"]
    assert {m.model.deployment for m in research if m.model} == {NEW_DEPLOYMENT}
    assert len(research) == len([m for m in research if m.model])
    # Other operations keep the seeded config.
    others = {m.model.deployment for r, m in agent.metas if r != "research" and m.model}
    assert NEW_DEPLOYMENT not in others
    run = await run_row(session_factory, run_id)
    assert run.versions["prompts"]["research"] == new
    assert run.versions["models"][Operation.RESEARCH_TURN.value] == model_version


class _Warnings:
    """Records `log.warning` calls (structlog caches a module's logger on
    first use, so `capture_logs` misses it once another test ran first)."""

    def __init__(self, real: object) -> None:
        self._real = real
        self.events: list[dict[str, object]] = []

    def warning(self, event: str, **kw: object) -> None:
        self.events.append({"event": event, **kw})

    def __getattr__(self, name: str) -> object:
        return getattr(self._real, name)


async def test_overrides_ignored_outside_eval_jobs(
    session_factory, make_runtime, user_id, registry, monkeypatch
) -> None:
    async with session_factory() as s:
        repo = LlmRegistryRepository(s)
        draft = await repo.create_prompt_draft("ask", "A DRAFT ask prompt.", origin="screen",
                                               user_id=None, note=None)
        job = await JobRepository(s).create(job_id=str(uuid.uuid4()), user_id=user_id,
                                            kind="ask", params={},
                                            correlation_id=str(uuid.uuid4()))
        await s.commit()
    live = await _live_version(session_factory, "ask")
    agent = RecordingAgent([AgentResponse(content="No answer in the filings.")])
    runtime = make_runtime(agent, registry=registry)
    run_id = await _submit(
        session_factory, user_id, "What was revenue?", spec=AskGraph(), api_job_id=job.id,
        params={"llm_overrides": {"prompt_ids": {"ask": draft.id}, "model_ids": {}}})
    logs = _Warnings(agent_runs.log)
    monkeypatch.setattr(agent_runs, "log", logs)
    assert await runtime.execute(run_id, 1) == "completed"

    assert agent.seen[0][0]["content"] == ASK_PROMPT.text  # never the draft
    run = await run_row(session_factory, run_id)
    assert run.versions["prompts"]["ask"] == live != draft.version
    assert any(e["event"] == "agent_run.llm_overrides_ignored" and e["job_kind"] == "ask"
               for e in logs.events), logs.events


class _ExtractMetas(AnsweringClient):
    """AnsweringClient that also keeps each call's CallMeta."""

    def __init__(self) -> None:
        super().__init__()
        self.metas: list[object] = []

    def extract(self, *, system: str, user: str, meta: object = None):  # type: ignore[no-untyped-def]
        self.metas.append(meta)
        return super().extract(system=system, user=user, meta=meta)


async def test_extraction_in_a_run_uses_the_runs_pinned_extract_model(
    session_factory, make_runtime, user_id, store, registry
) -> None:
    """Spec sec 5.2: the Extraction specialist's `run_extraction` reads with
    the run's own pin -- the `extract.field` model `agent_run.versions`
    records -- not the client's settings deployment."""
    embedder, vector_store = FakeEmbeddingClient(dim=8), FakeVectorStore()
    doc_id = await indexed_report(session_factory, store, embedder=embedder,
                                  vector_store=vector_store)
    async with session_factory() as s:
        schemas = SchemaService(s, user_id)
        schema = await schemas.create(name="Pinned statements", description="")
        draft = await schemas.draft(schema.id)
        draft = await schemas.replace_draft(
            schema.id, revision=draft.revision,
            fields=[{"name": "Revenue", "tag": "REV", "group": "pl"}],
            groups=[{"key": "pl", "title": "Profit and Loss", "retrieval_query": "Revenue"}])
        await schemas.publish(schema.id, revision=draft.revision, notes="v1")
        await s.commit()
    model_version = await _new_live_model(session_factory, Operation.EXTRACT_FIELD)
    agent = RoleAgent({
        "understand": [reply({"intent": "investigation", "company_names": [],
                              "fiscal_years": [], "basis": "consolidated"})],
        "plan": [reply({"tasks": [{"key": "t1", "specialist": "extraction",
                                   "description": "Extract revenue"}]})],
        "extraction": [
            call("run_extraction", call_id="c1", schema_id=schema.id, report_ids=[doc_id]),
            reply({"summary": "Extracted revenue", "claims": [
                {"text": "Revenue was extracted", "kind": "qualitative",
                 "evidence_ids": []}]}),
        ],
        "verify": [reply({"verdicts": [{"claim_id": "t1.1", "verdict": "unsupported"}]})],
    })
    model = _ExtractMetas()
    runtime = make_runtime(agent, registry=registry, extractor=model, embedder=embedder,
                           vector_store=vector_store,
                           graphs={SUPERVISOR_GRAPH: SupervisorGraph()})
    run_id = await _submit(session_factory, user_id, "Extract revenue from this Report")
    assert await runtime.execute(run_id, 1) == "completed"

    assert model.metas, "the extraction called the model"
    assert {(m.model.deployment, m.model.version) for m in model.metas} == {  # type: ignore[attr-defined]
        (NEW_DEPLOYMENT, model_version)}
    run = await run_row(session_factory, run_id)
    assert run.versions["models"][Operation.EXTRACT_FIELD.value] == model_version


# --------------------------------------------------------------------------
# A registry that stalls (#174): the pin is read BEFORE the run is claimed, so
# nothing is locked while it is read, and the read is bounded.
# --------------------------------------------------------------------------

READ_TIMEOUT = 1.0


@pytest.fixture
def bounded_registry(session_factory, seeded) -> LlmRegistry:  # type: ignore[no-untyped-def]
    return LlmRegistry(session_factory, refresh_seconds=0.0, read_timeout=READ_TIMEOUT,
                       fallback=fallback_versions(get_settings(), ALL_PROMPTS))


@asynccontextmanager
async def _registry_locked(session_factory) -> AsyncIterator[None]:  # type: ignore[no-untyped-def]
    """Every registry read waits in Postgres, as behind a migration's lock."""
    async with session_factory() as s:
        await s.execute(text("LOCK TABLE llm_prompt_version IN ACCESS EXCLUSIVE MODE"))
        yield
        await s.rollback()


async def _registry_read_waiting(session_factory) -> None:  # type: ignore[no-untyped-def]
    async with asyncio.timeout(20):
        while True:
            async with session_factory() as s:
                if await s.scalar(text(
                        "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock' "
                        "AND datname = current_database() "
                        "AND query LIKE '%FROM llm_prompt_version%'")):
                    return
            await asyncio.sleep(0.02)


async def _touch_run(session_factory, run_id: str) -> None:  # type: ignore[no-untyped-def]
    """Another session updates the run row; raises if somebody holds it."""
    async with session_factory() as s:
        await s.execute(text("SET LOCAL lock_timeout = '500ms'"))
        await s.execute(text("UPDATE agent_run SET request = request WHERE id = :id"),
                        {"id": run_id})
        await s.commit()


async def _eval_child(session_factory, user_id: str) -> str:  # type: ignore[no-untyped-def]
    """A run of an `llm_eval` job whose overrides name a real draft."""
    async with session_factory() as s:
        draft = await LlmRegistryRepository(s).create_prompt_draft(
            "ask", "A DRAFT ask prompt.", origin="screen", user_id=None, note=None)
        job = await JobRepository(s).create(job_id=str(uuid.uuid4()), user_id=user_id,
                                            kind="llm_eval", params={"child": True},
                                            correlation_id=str(uuid.uuid4()))
        await s.commit()
    return await _submit(
        session_factory, user_id, "What was revenue?", spec=AskGraph(), api_job_id=job.id,
        params={"llm_overrides": {"prompt_ids": {"ask": draft.id}, "model_ids": {}}})


async def test_a_blocked_registry_holds_no_lock_on_the_run_and_the_run_still_ends(
    session_factory, make_runtime, user_id, bounded_registry
) -> None:
    agent = RecordingAgent([AgentResponse(content="No answer in the filings.")])
    runtime = make_runtime(agent, registry=bounded_registry)
    run_id = await _submit(session_factory, user_id, "What was revenue?", spec=AskGraph())
    async with _registry_locked(session_factory):
        delivery = asyncio.create_task(runtime.execute(run_id, 1))
        await _registry_read_waiting(session_factory)
        await _touch_run(session_factory, run_id)
        # Still locked: the outage fallback answers, within the bound.
        assert await asyncio.wait_for(delivery, 20) == "completed"
    run = await run_row(session_factory, run_id)
    assert run.versions["source"] == "code_fallback"
    assert agent.seen[0][0]["content"] == ASK_PROMPT.text
    assert (await event_types(session_factory, run_id))[:4] == [
        "run.queued", "run.started", "task.started", "agent.started"]


async def test_a_blocked_registry_rejects_a_run_with_overrides(
    session_factory, make_runtime, user_id, bounded_registry
) -> None:
    agent = RecordingAgent([AgentResponse(content="never asked")])
    runtime = make_runtime(agent, registry=bounded_registry)
    run_id = await _eval_child(session_factory, user_id)
    async with _registry_locked(session_factory):
        delivery = asyncio.create_task(runtime.execute(run_id, 1))
        await _registry_read_waiting(session_factory)
        await _touch_run(session_factory, run_id)
        assert await asyncio.wait_for(delivery, 20) == "failed"
    assert agent.seen == []  # never run on live
    run = await run_row(session_factory, run_id)
    assert run.status == "failed" and run.versions is None
    assert "registry could not be read for llm_overrides" in run.error
    assert "TimeoutError" in run.error


class _GatedRegistry(LlmRegistry):
    """Reads what is live, then holds the answer until released."""

    def __init__(self, session_factory) -> None:  # type: ignore[no-untyped-def]
        super().__init__(session_factory, refresh_seconds=0.0,
                         fallback=fallback_versions(get_settings(), ALL_PROMPTS))
        self.pinned, self.release = asyncio.Event(), asyncio.Event()

    async def pin(self) -> PinnedVersions:
        pinned = await super().pin()
        self.pinned.set()
        await self.release.wait()
        return pinned


class _WorkerLost(BaseException):
    """The worker process dying (see test_durability): nothing handles it."""


class _DyingAgent(RecordingAgent):
    def complete(self, messages, tools, *, meta=None, require_tool=False):  # type: ignore[no-untyped-def]
        raise _WorkerLost


async def test_a_cancel_while_pinning_is_honoured(
    session_factory, make_runtime, user_id, seeded
) -> None:
    registry = _GatedRegistry(session_factory)
    agent = RecordingAgent([AgentResponse(content="never asked")])
    runtime = make_runtime(agent, registry=registry)
    run_id = await _submit(session_factory, user_id, "What was revenue?", spec=AskGraph())
    delivery = asyncio.create_task(runtime.execute(run_id, 1))
    await asyncio.wait_for(registry.pinned.wait(), 20)
    async with session_factory() as s:
        await s.execute(text("SET LOCAL lock_timeout = '500ms'"))
        cancelled = await AgentRunService.cancel(s, run_id, user_id)
        await s.commit()
    assert cancelled.status == "cancelled"  # no worker holds it yet: at once
    registry.release.set()
    assert await asyncio.wait_for(delivery, 20) == "finished"
    assert agent.seen == []
    run = await run_row(session_factory, run_id)
    assert run.status == "cancelled" and run.versions is None
    assert await event_types(session_factory, run_id) == ["run.queued", "run.cancelled"]


async def test_a_worker_lost_while_pinning_leaves_a_run_the_redelivery_executes(
    session_factory, make_runtime, user_id, registry
) -> None:
    gated = _GatedRegistry(session_factory)
    run_id = await _submit(session_factory, user_id, "What was revenue?", spec=AskGraph())
    delivery = asyncio.create_task(make_runtime(None, registry=gated).execute(run_id, 1))
    await asyncio.wait_for(gated.pinned.wait(), 20)
    delivery.cancel()
    with pytest.raises(asyncio.CancelledError):
        await delivery
    run = await run_row(session_factory, run_id)
    assert (run.status, run.lease_token, run.versions) == ("queued", None, None)

    agent = RecordingAgent([AgentResponse(content="No answer in the filings.")])
    assert await make_runtime(agent, registry=registry).execute(run_id, 1) == "completed"
    assert (await event_types(session_factory, run_id)).count("run.started") == 1


@pytest.mark.parametrize("lost", [False, True])
async def test_versions_another_worker_stored_while_we_pinned_are_kept(
    session_factory, make_runtime, user_id, registry, lost
) -> None:
    """This delivery reads live, slowly. Meanwhile another one claims the run
    and stores its pin. While that worker lives, this delivery writes nothing;
    once its lease is stale, this one takes the run over on the STORED
    versions, not on those it read."""
    old = await _live_version(session_factory, "ask")
    run_id = await _submit(session_factory, user_id, "What was revenue?", spec=AskGraph())
    new = await _new_live_prompt(session_factory, "ask", "A newer ask prompt.")
    gated = _GatedRegistry(session_factory)
    agent = RecordingAgent([AgentResponse(content="No answer in the filings.")])
    delivery = asyncio.create_task(make_runtime(agent, registry=gated).execute(run_id, 1))
    await asyncio.wait_for(gated.pinned.wait(), 20)

    async with session_factory() as s:  # the other worker pins the older version
        repo = LlmRegistryRepository(s)
        await repo.rollback("prompt", (await repo.prompt_version("ask", old)).id, user_id=None)
        await s.commit()
    with pytest.raises(_WorkerLost):
        await asyncio.wait_for(
            make_runtime(_DyingAgent([]), registry=registry).execute(run_id, 1), 20)
    before = await run_row(session_factory, run_id)
    assert before.versions["prompts"]["ask"] == old != new
    if lost:
        await make_stale(session_factory, run_id)
    gated.release.set()

    assert await asyncio.wait_for(delivery, 20) == ("completed" if lost else "held")
    after = await run_row(session_factory, run_id)
    assert after.versions["prompts"]["ask"] == old
    if lost:
        assert agent.seen[0][0]["content"] == ASK_PROMPT.text
    else:
        assert agent.seen == []
        assert (after.lease_token, after.versions) == (before.lease_token, before.versions)
