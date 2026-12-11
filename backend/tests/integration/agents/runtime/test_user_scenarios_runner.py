"""Layer 7 end to end over the REAL application path: the scenario runner
talks to the in-process app over HTTP (auth, Conversations API, jobs,
agent-run endpoints), each turn is a real supervisor run executed by the
real runtime against the database, and the model is a scripted RoleAgent.
NO Azure call anywhere in this file.

No worker consumes the queue here, so the runner's poll wait is where the
test plays the worker (test_eval_answers.py's pattern): it executes each
queued supervisor run of this Invitee with the next scripted model."""

import contextlib
import sys
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import text as sa_text

from fdi.modules.evaluation.domain.scenarios.models import parse_scenario
from fdi.modules.research.supervisor.graph import SupervisorGraph
from fdi.modules.research.supervisor.state import SUPERVISOR_GRAPH
from tests.integration.agents.runtime.conftest import new_user, run_row
from tests.integration.agents.runtime.supervisor_support import (
    Acme,
    RoleAgent,
    call,
    reply,
    seed_acme,
    text,
)
from tests.integration.agents.runtime.test_conversations_api import (  # noqa: F401 -- fixtures
    make_client,
)

sys.path.insert(0, str(Path(__file__).resolve().parents[5] / "scripts"))

from eval_user_scenarios import (  # noqa: E402
    Journal,
    ScenarioRunner,
    replay,
    run_scenarios,
)

pytestmark = pytest.mark.integration


@pytest.fixture
async def acme(session_factory, store) -> Acme:
    return await seed_acme(session_factory, store)


def _revenue(acme: Acme) -> dict[str, object]:
    return {"text": "Revenue from operations was ₹2,67,021 crore in FY2025-26",
            "kind": "figure", "evidence_ids": [acme.fact("RFOGRS")], "concept": "RFOGRS",
            "fiscal_year": "FY2025-26", "basis": "consolidated", "value": "2,67,021",
            "unit": "crore"}


def _answering(acme: Acme) -> RoleAgent:
    return RoleAgent({
        "understand": [reply({"intent": "lookup", "company_names": [acme.name],
                              "fiscal_years": ["FY2025-26"]})],
        "research": [call("get_financial_fact", concept="RFOGRS", fiscal_year="FY2025-26"),
                     reply({"claims": [_revenue(acme)]})],
        "synthesize": [text("Revenue was ₹2,67,021 crore [1].")],
    })


async def _doc_key(session_factory, doc_id: str) -> str:  # type: ignore[no-untyped-def]
    async with session_factory() as s:
        return str((await s.execute(sa_text("SELECT doc_key FROM document WHERE id = :id"),
                                    {"id": doc_id})).scalar_one())


def _scenario(doc_key: str) -> Any:
    gold = {"scored_as": "fact_lookup", "doc_keys": [doc_key],
            "gold": {"answerable": True,
                     "values": [{"value": 267021.0, "unit": "INR crore", "tolerance": 0.5}],
                     "evidence": [{"doc_key": doc_key, "page": 4}]}}
    turn = {"scope": {"fiscal_years": ["FY2025-26"]},
            "intents": [{"intent_id": "revenue", "description": "revenue", "gold": gold}]}
    return parse_scenario({
        "scenario_id": "US-MTN-990", "version": "it", "category": "multi_turn",
        "complexity": "L4", "persona": "investor", "description": "integration",
        "conversation": [
            {"turn_id": 1, "user_query": "What was ACME's revenue in FY2025-26?",
             "behavior": {"intents": ["lookup"]}, **turn},
            {"turn_id": 2, "user_query": "Say that revenue figure again?",
             "behavior": {"context_dependent": True}, **turn},
        ],
        "review": {"status": "reviewed"},
    })


class Worker:
    """Plays the agent worker inside the runner's poll wait: every queued
    supervisor run of `user_id` executes with the next scripted model; once
    the scripts run out it does nothing (the run then stays queued)."""

    def __init__(self, session_factory, make_runtime, user_id: str,  # type: ignore[no-untyped-def]
                 agents: Sequence[RoleAgent]) -> None:
        self._sf = session_factory
        self._make_runtime = make_runtime
        self._user = user_id
        self._agents = list(agents)
        self.executed: list[str] = []
        self.waited = 0.0

    async def sleep(self, seconds: float) -> None:
        self.waited += seconds
        async with self._sf() as s:
            queued = (await s.execute(sa_text(
                "SELECT id FROM agent_run WHERE user_id = :u AND status = 'queued' "
                "AND graph = :g ORDER BY created_at"),
                {"u": self._user, "g": SUPERVISOR_GRAPH})).scalars().all()
        for run_id in queued:
            if not self._agents:
                return
            runtime = self._make_runtime(self._agents.pop(0),
                                         graphs={SUPERVISOR_GRAPH: SupervisorGraph()})
            # A model failure is recorded on the run; a worker would only log it.
            with contextlib.suppress(AssertionError):
                await runtime.execute(str(run_id), 1)
            self.executed.append(str(run_id))

    def clock(self) -> float:
        return self.waited


async def _run(client, journal: Journal, worker: Worker, scenario: Any,  # type: ignore[no-untyped-def]
               *, turn_timeout: float = 600.0) -> None:
    # A fresh run id per run: audit rows are keyed by the request id it yields.
    runner = ScenarioRunner(client, journal, f"it-{uuid.uuid4().hex}", poll_interval=1.0,
                            turn_timeout=turn_timeout, sleep=worker.sleep, clock=worker.clock)
    await run_scenarios(runner, [scenario], {}, concurrency=1)


async def test_a_two_turn_scenario_runs_through_the_real_conversations_api(
    make_client, make_runtime, acme, session_factory, tmp_path,  # noqa: F811
) -> None:
    from fdi.modules.evaluation.domain.scenarios.scoring import score_scenario

    user = await new_user(session_factory)
    scenario = _scenario(await _doc_key(session_factory, acme.doc_2026))
    worker = Worker(session_factory, make_runtime, user, [_answering(acme), _answering(acme)])
    journal = Journal(tmp_path / "journal.jsonl")
    async with make_client(user) as client:
        await _run(client, journal, worker, scenario)

    progress = replay(Journal.read(tmp_path / "journal.jsonl"))["US-MTN-990"]
    assert progress.finished and len(worker.executed) == 2
    first, second = progress.observed[1], progress.observed[2]
    assert first.executed and second.executed, (first.error, second.error)
    # Both turns ran in ONE real Conversation, as the user's own words.
    assert first.conversation_id == second.conversation_id == progress.conversation_id
    async with session_factory() as s:
        rows = (await s.execute(sa_text(
            "SELECT role, text FROM conversation_message WHERE conversation_id = :c "
            "ORDER BY seq"), {"c": progress.conversation_id})).all()
    users = [t for r, t in rows if r == "user"]
    assert users == ["What was ACME's revenue in FY2025-26?", "Say that revenue figure again?"]
    # The correlation id the runner sent is the run's.
    run = await run_row(session_factory, first.run_id)
    assert run.correlation_id == first.correlation_id
    assert first.correlation_id is not None
    assert first.correlation_id.startswith("l7.")
    assert first.correlation_id.endswith(".US-MTN-990.t1")
    # What the real endpoints reported was read back.
    assert first.intent == "lookup" and first.response_kind == "answer"
    assert first.scope_fiscal_years == ("FY2025-26",)
    assert first.tool_trace == ("get_financial_fact",)
    assert first.claims and first.claims[0].concept == "RFOGRS"
    assert first.usage is not None and first.tool_calls is not None

    score = score_scenario(scenario, progress.observed)
    checks = {c.name: c.outcome for t in score.turns for c in t.checks}
    assert checks["intent:revenue"] == "pass"
    assert {c.name: c.outcome for c in score.checks}["session_continuity"] == "pass"
    # Two turns stating the same verified figure do not contradict each other.
    assert score.consistency_pairs >= 1 and score.contradictions == ()


async def test_a_failed_run_is_an_execution_error_and_a_stuck_one_is_cancelled(
    make_client, make_runtime, acme, session_factory, tmp_path,  # noqa: F811
) -> None:
    user = await new_user(session_factory)
    scenario = _scenario(await _doc_key(session_factory, acme.doc_2026))
    # Turn 1: the model has nothing scripted for research -> the run fails.
    # Turn 2: no model at all -> the run never leaves the queue -> timeout.
    broken = RoleAgent({"understand": [reply({"intent": "lookup", "company_names": [acme.name],
                                              "fiscal_years": ["FY2025-26"]})]})
    worker = Worker(session_factory, make_runtime, user, [broken])
    journal = Journal(tmp_path / "journal.jsonl")
    async with make_client(user) as client:
        await _run(client, journal, worker, scenario, turn_timeout=5.0)

    progress = replay(Journal.read(tmp_path / "journal.jsonl"))["US-MTN-990"]
    first, second = progress.observed[1], progress.observed[2]
    assert not first.executed and first.error_kind == "orchestration", first.error
    assert not second.executed and "timed out" in (second.error or "")
    stuck = await run_row(session_factory, second.run_id)
    assert stuck.status == "cancelled"  # the runner cancelled the run it gave up on

    from fdi.modules.evaluation.domain.scenarios.scoring import score_scenario

    score = score_scenario(scenario, progress.observed)
    assert score.status == "error"  # never scored as a wrong answer
    kinds = sorted(c.failure_category or "" for _, c in score.failures())
    assert kinds == ["agent_orchestration_failure", "infrastructure_failure"]
