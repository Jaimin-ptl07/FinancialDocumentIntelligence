"""The supervisor graph end to end (S7): what an Invitee gets for a question --
the answer, each Claim's status, the citations, a clarifying question or a
refusal -- over a real two-year Company fixture and real tools, with a
scripted model. Never node order."""

import json
import uuid
from collections.abc import Iterator

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from sqlalchemy import text as sa_text

from fdi.modules.agents import prompts as prompts
from fdi.modules.agents.domain.answer_policy import unverified_figures
from fdi.modules.agents.domain.claims import figures_in
from fdi.modules.agents.domain.runtime import Budget
from fdi.modules.agents.repositories.runs import AgentRunRepository
from fdi.modules.companies.models import Company
from fdi.modules.research.supervisor.graph import SupervisorGraph
from fdi.modules.research.supervisor.state import SUPERVISOR_GRAPH
from fdi.observability import tracing
from fdi.shared.llm.call import Operation
from tests.integration.agents.runtime.conftest import BIG_BUDGET, event_types, run_row
from tests.integration.agents.runtime.supervisor_support import (
    Acme,
    RoleAgent,
    call,
    reply,
    seed_acme,
    text,
)

pytestmark = pytest.mark.integration


@pytest.fixture
async def acme(session_factory, store) -> Acme:
    return await seed_acme(session_factory, store)


async def _submit(session_factory, user_id, question: str, budget: Budget = BIG_BUDGET) -> str:
    from fdi.modules.agents.runtime.runs import AgentRunService

    async with session_factory() as s:
        submitted = await AgentRunService.submit(
            s, SupervisorGraph(), user_id=user_id, request=question, params={},
            base_budget=budget, correlation_id=str(uuid.uuid4()))
        await s.commit()
    return submitted.run_id


def _runtime(make_runtime, agent):  # type: ignore[no-untyped-def]
    return make_runtime(agent, graphs={SUPERVISOR_GRAPH: SupervisorGraph()})


def _revenue_claim(acme: Acme, value: str = "2,67,021") -> dict[str, object]:
    return {"text": f"Revenue from operations was ₹{value} crore in FY2025-26",
            "kind": "figure", "evidence_ids": [acme.fact("RFOGRS")], "concept": "RFOGRS",
            "fiscal_year": "FY2025-26", "basis": "consolidated", "value": value,
            "unit": "crore"}


async def test_a_lookup_takes_the_fast_path_and_answers_with_a_verified_cited_figure(
    session_factory, make_runtime, user_id, acme
) -> None:
    agent = RoleAgent({
        "understand": [reply({"intent": "lookup", "company_names": [acme.name],
                              "fiscal_years": ["FY2025-26"], "basis": "consolidated"})],
        "research": [call("get_financial_fact", concept="RFOGRS", fiscal_year="FY2025-26"),
                     reply({"summary": "found", "claims": [_revenue_claim(acme)]})],
        "synthesize": [text(f"{acme.name}'s FY2025-26 consolidated revenue from operations "
                            "was ₹2,67,021 crore [1].")],
    })
    run_id = await _submit(session_factory, user_id, "What was ACME's revenue in FY2025-26?")
    assert await _runtime(make_runtime, agent).execute(run_id, 1) == "completed"

    assert agent.roles() == ["understand", "research", "research", "synthesize"]  # no planner
    run = await run_row(session_factory, run_id)
    result = run.result
    assert result["kind"] == "answer" and "2,67,021" in result["answer"]
    assert not result["policy_replaced"]
    (claim,) = result["claims"]
    assert claim["status"] == "verified"
    assert {c["check"]: c["passed"] for c in claim["checks"]}["value"] is True
    (citation,) = result["citations"]
    assert citation["doc_id"] == acme.doc_2026 and citation["page"] == 4
    assert citation["claims"] == [1]
    assert result["scope"]["company_id"] == acme.company_id
    # Registry R2: the versions pinned at claim (no registry here: the code's
    # prompts, and no model config, so the client's own model).
    assert run.versions["prompts"]["research"] >= 1 and run.versions["models"] == {}
    assert run.versions["graph"] == SUPERVISOR_GRAPH and "research" in run.versions["hashes"]
    types = await event_types(session_factory, run_id)
    assert {"scope.resolved", "plan.created", "claims.verified"} <= set(types)
    async with session_factory() as s:
        tasks = await AgentRunRepository(s).tasks(run_id)
    assert sorted(t.specialist for t in tasks) == ["research", "supervisor", "verification"]


async def test_a_specialist_must_call_a_tool_before_it_may_answer(
    session_factory, make_runtime, user_id, acme
) -> None:
    """Offered its tools on "auto", GPT-4.1 wrote research findings from its
    own knowledge and called none, so no claim had Evidence and Research
    answered "could not verify". A task's first turn now requires a tool;
    later turns may answer. Only a specialist's turns: the supervisor's own
    (understand, synthesize) are offered no tools at all."""
    agent = RoleAgent({
        "understand": [reply({"intent": "lookup", "company_names": [acme.name],
                              "fiscal_years": ["FY2025-26"], "basis": "consolidated"})],
        "research": [call("get_financial_fact", concept="RFOGRS", fiscal_year="FY2025-26"),
                     reply({"summary": "found", "claims": [_revenue_claim(acme)]})],
        "synthesize": [text(f"{acme.name}'s FY2025-26 consolidated revenue from operations "
                            "was ₹2,67,021 crore [1].")],
    })
    run_id = await _submit(session_factory, user_id, "What was ACME's revenue in FY2025-26?")
    assert await _runtime(make_runtime, agent).execute(run_id, 1) == "completed"

    assert agent.required == [("understand", False), ("research", True),
                              ("research", False), ("synthesize", False)]
    # The specialist also sees the conversation, so a follow-up turn ("and
    # consolidated?") is read with the question it answers.
    research_intro = json.loads(str(agent.calls[1][1][1]["content"]))
    assert research_intro["conversation"] == []  # a first question: nothing before it


async def test_a_hallucinated_figure_is_caught_researched_again_and_never_answered(
    session_factory, make_runtime, user_id, acme
) -> None:
    wrong_pat = {"text": "Profit after tax was ₹52,000 crore in FY2025-26", "kind": "figure",
                 "evidence_ids": [acme.fact("PATR")], "concept": "PATR",
                 "fiscal_year": "FY2025-26", "basis": "consolidated", "value": "52,000",
                 "unit": "crore"}
    right_pat = {**wrong_pat, "text": "Profit after tax was ₹49,454 crore in FY2025-26",
                 "value": "49,454"}
    agent = RoleAgent({
        "understand": [reply({"intent": "lookup", "company_names": [acme.name],
                              "fiscal_years": ["FY2025-26"]})],
        "research:revenue and profit": [
            reply({"claims": [_revenue_claim(acme), wrong_pat]})],
        "research:establishes these figures": [
            call("get_financial_fact", concept="PATR", fiscal_year="FY2025-26"),
            reply({"claims": [right_pat]})],
        # The writer misbehaves and restates the unverified figure.
        "synthesize": [text("Revenue was ₹2,67,021 crore [1] and profit ₹52,000 crore.")],
    })
    run_id = await _submit(session_factory, user_id,
                           "What were ACME's revenue and profit in FY2025-26?")
    assert await _runtime(make_runtime, agent).execute(run_id, 1) == "completed"

    result = (await run_row(session_factory, run_id)).result
    statuses = {c["text"]: c["status"] for c in result["claims"]}
    assert statuses[wrong_pat["text"]] == "contradicted"
    assert statuses[right_pat["text"]] == "verified"
    assert result["policy_replaced"]
    assert "52,000" not in result["answer"]
    assert "49,454" in result["answer"] and "2,67,021" in result["answer"]
    (listed,) = result["not_verified"]
    assert listed["status"] == "contradicted" and "49,454" in listed["reason"]


def _investigation(acme: Acme) -> RoleAgent:
    """A two-task investigation: plan, two research tasks (one following a
    note), a qualitative verdict, a synthesized answer."""
    explanation = {"text": "Other income rose mainly on higher interest income from treasury "
                           "investments", "kind": "qualitative", "evidence_ids": [acme.note]}
    figure = {"text": "Other income was ₹4,402 crore in FY2025-26", "kind": "figure",
              "evidence_ids": [acme.fact("TOTOTIN")], "concept": "TOTOTIN",
              "fiscal_year": "FY2025-26", "basis": "consolidated", "value": "4,402",
              "unit": "crore"}
    agent = RoleAgent({
        "understand": [reply({"intent": "investigation", "company_names": [acme.name],
                              "fiscal_years": ["FY2025-26"], "basis": "consolidated"})],
        "plan": [reply({"tasks": [
            {"key": "t1", "specialist": "research", "description": "Find other income"},
            {"key": "t2", "specialist": "research", "depends_on": ["t1"],
             "description": "Explain the change in other income"}]})],
        "research:Find other income": [
            call("get_financial_fact", concept="TOTOTIN", fiscal_year="FY2025-26"),
            reply({"claims": [figure]})],
        "research:Explain the change": [
            call("get_note_references", evidence_id=acme.other_income_line),
            reply({"claims": [explanation]})],
        "verify": [reply({"verdicts": [{"claim_id": "t2.1", "verdict": "supported",
                                        "rationale": "note 24 says so"}]})],
        "synthesize": [text("Other income was ₹4,402 crore [1], mainly on higher treasury "
                            "interest income [2].")],
    })
    return agent


async def test_an_investigation_plans_follows_a_note_and_verifies_an_explanation(
    session_factory, make_runtime, user_id, acme
) -> None:
    agent = _investigation(acme)
    run_id = await _submit(session_factory, user_id, "Why did ACME's other income rise?")
    assert await _runtime(make_runtime, agent).execute(run_id, 1) == "completed"

    result = (await run_row(session_factory, run_id)).result
    assert [c["status"] for c in result["claims"]] == ["verified", "verified"]
    support = next(c for c in result["claims"] if c["kind"] == "qualitative")
    assert any(ch["check"] == "qualitative_support" and ch["detail"].startswith(
        "model judgement") for ch in support["checks"])
    assert {c["kind"] for c in result["citations"]} == {"fact", "note"}
    # The note's text reached the verifier as DATA, inside its block.
    verifier_prompt = next(m for r, m, _ in agent.calls if r == "verify")[1]["content"]
    assert "<report_data>" in str(verifier_prompt) and "treasury" in str(verifier_prompt)
    # The dependent task ran after the one it depends on.
    roles = agent.roles()
    assert roles.index("research:Explain the change") > roles.index("research:Find other income")


async def test_an_ambiguous_company_gets_a_clarifying_question_not_a_guess(
    session_factory, make_runtime, user_id, store
) -> None:
    tag = uuid.uuid4().hex[:6]
    async with session_factory() as s:
        for i, suffix in enumerate(("Industries", "Laboratories")):
            s.add(Company(id=str(uuid.uuid4()), cin=f"U{tag.upper()}{i}".ljust(21, "0")[:21],
                          name=f"Globex{tag} {suffix}"))
        await s.commit()
    agent = RoleAgent({"understand": [reply({"intent": "lookup",
                                             "company_names": [f"Globex{tag}"]})]})
    run_id = await _submit(session_factory, user_id, f"Revenue of Globex{tag}?")
    assert await _runtime(make_runtime, agent).execute(run_id, 1) == "completed"
    result = (await run_row(session_factory, run_id)).result
    assert result["kind"] == "clarification"
    assert "Industries" in result["answer"] and "Laboratories" in result["answer"]
    assert agent.roles() == ["understand"]  # nothing researched


async def test_a_misspelled_company_gets_did_you_mean_not_a_refusal(
    session_factory, make_runtime, user_id
) -> None:
    """#136: "reliane industries" was answered "FDI holds no Reports for a
    company called ..." though FDI held Reliance Industries'. A near miss is
    asked back, never scoped to silently."""
    tag = uuid.uuid4().hex[:6]
    letters = tag.translate(str.maketrans("0123456789", "ghijklmnop"))  # a word, not a code
    name = f"Reliance{letters} Industries Limited"
    async with session_factory() as s:
        s.add(Company(id=str(uuid.uuid4()), cin=f"L{tag.upper()}".ljust(21, "0")[:21],
                      name=name))
        await s.commit()
    typo = f"reliane{letters} industries"
    agent = RoleAgent({"understand": [reply({"intent": "lookup", "company_names": [typo]})]})
    run_id = await _submit(session_factory, user_id, f"Standalone revenue of {typo}?")
    assert await _runtime(make_runtime, agent).execute(run_id, 1) == "completed"
    result = (await run_row(session_factory, run_id)).result
    assert result["kind"] == "clarification"
    assert f"Did you mean {name}?" in result["answer"]
    assert agent.roles() == ["understand"]  # nothing researched, nothing guessed


async def test_an_unknown_company_is_no_reports_not_out_of_scope(
    session_factory, make_runtime, user_id
) -> None:
    """A name FDI holds nothing like is still refused -- as "no Reports for
    that Company", which the scope records, not as an out-of-scope question."""
    unknown = f"Zebra{uuid.uuid4().hex[:6]} Unicorn Holdings"
    agent = RoleAgent({"understand": [reply({"intent": "lookup", "company_names": [unknown]})]})
    run_id = await _submit(session_factory, user_id, f"Revenue of {unknown}?")
    await _runtime(make_runtime, agent).execute(run_id, 1)
    result = (await run_row(session_factory, run_id)).result
    assert result["kind"] == "refusal"
    assert f"FDI holds no Reports for a company called \"{unknown}\"" in result["answer"]
    assert result["scope"] == {"unknown_company": unknown}


async def test_out_of_scope_is_said_plainly(session_factory, make_runtime, user_id) -> None:
    agent = RoleAgent({"understand": [reply({"intent": "out_of_scope"})]})
    run_id = await _submit(session_factory, user_id, "What's the weather in Pune?")
    await _runtime(make_runtime, agent).execute(run_id, 1)
    result = (await run_row(session_factory, run_id)).result
    assert result["kind"] == "refusal" and result["claims"] == []
    assert "not one the Reports can answer" in result["answer"]
    assert "FDI holds" not in result["answer"]  # it names no Company


async def test_a_forecast_is_refused_with_why_and_what_fdi_holds(
    session_factory, make_runtime, user_id, acme
) -> None:
    """F-AN-4: a forecast got only "not one the Reports can answer". The
    refusal now says the Reports hold reported results, not forecasts, that
    FDI holds no Report for the asked year, and which years it does hold."""
    agent = RoleAgent({"understand": [reply({
        "intent": "out_of_scope", "company_names": [acme.name],
        "fiscal_years": ["FY2029-30"]})]})
    run_id = await _submit(session_factory, user_id,
                           f"What will {acme.name}'s revenue be in FY2029-30?")
    assert await _runtime(make_runtime, agent).execute(run_id, 1) == "completed"
    result = (await run_row(session_factory, run_id)).result
    answer = result["answer"]
    assert result["kind"] == "refusal" and result["claims"] == []
    assert "does not forecast" in answer
    assert f"FDI holds no Report of {acme.name} for FY2029-30." in answer
    assert f"FDI holds FY2024-25 and FY2025-26 for {acme.name}." in answer
    assert agent.roles() == ["understand"]  # nothing researched


async def test_budget_exhaustion_answers_inconclusively_never_with_a_guess(
    session_factory, make_runtime, user_id, acme
) -> None:
    agent = RoleAgent({
        "understand": [reply({"intent": "lookup", "company_names": [acme.name]}, tokens=900)],
        "research": [call("search_company_documents", query="revenue", tokens=900)],
    })
    budget = Budget(max_steps=12, max_tokens=1_500)
    run_id = await _submit(session_factory, user_id, "Revenue?", budget=budget)
    assert await _runtime(make_runtime, agent).execute(run_id, 1) == "completed_partial"
    run = await run_row(session_factory, run_id)
    assert run.stop_reason == "max_tokens"
    assert "could not verify" in run.result["answer"]
    assert "synthesize" not in agent.roles()  # no model call after the token budget


async def test_research_tools_are_refused_when_not_allowed_or_invalid(
    session_factory, make_runtime, user_id, acme
) -> None:
    agent = RoleAgent({
        "understand": [reply({"intent": "lookup", "company_names": [acme.name]})],
        "research": [
            call("delete_report", doc_id=acme.doc_2026),
            call("get_financial_fact", call_id="c2", concept="RFOGRS", fiscal_year="2026"),
            reply({"claims": []}),
            reply({"claims": []}),
        ],
    })
    run_id = await _submit(session_factory, user_id, "Revenue?")
    await _runtime(make_runtime, agent).execute(run_id, 1)
    async with session_factory() as s:
        made = await AgentRunRepository(s).invocations(run_id)
    errors = [str(i.error) for i in made]
    assert any("unknown tool 'delete_report'" in e for e in errors)
    assert any("invalid arguments" in e and "fiscal_year" in e for e in errors)
    assert all(i.write_class == "read_only" for i in made)


async def test_every_model_call_says_what_it_is(session_factory, make_runtime, user_id,
                                                acme) -> None:
    """#102 (LLM observability O1): every model call of a run carries its
    CallMeta -- operation, prompt name, version and hash; the Agent task and
    step on a specialist's turns -- and the usage ledger records it."""
    agent = _investigation(acme)
    run_id = await _submit(session_factory, user_id, "Why did ACME's other income rise?")
    assert await _runtime(make_runtime, agent).execute(run_id, 1) == "completed"

    expected = {
        "understand": (Operation.UNDERSTAND, prompts.UNDERSTAND),
        "plan": (Operation.PLAN, prompts.PLAN),
        "research:Find other income": (Operation.RESEARCH_TURN, prompts.RESEARCH),
        "research:Explain the change": (Operation.RESEARCH_TURN, prompts.RESEARCH),
        "verify": (Operation.VERIFY_QUALITATIVE, prompts.VERIFY),
        "synthesize": (Operation.SYNTHESIZE, prompts.SYNTHESIZE),
    }
    assert {role for role, _ in agent.metas} == set(expected)
    for role, meta in agent.metas:
        operation, prompt = expected[role]
        assert (meta.operation, meta.prompt_name, meta.prompt_version, meta.prompt_hash) == (
            operation, prompt.name, prompt.version, prompt.hash), role
        assert meta.attempt_of is None, role
    turns = [(role, m) for role, m in agent.metas if role.startswith("research:")]
    assert len(turns) == 4  # two tasks x (a tool call, then the findings)
    for role, meta in turns:
        assert meta.agent == "research" and meta.task_id, role
    by_task: dict[str, list[int | None]] = {}
    for _, meta in turns:
        by_task.setdefault(str(meta.task_id), []).append(meta.step)
    assert sorted(by_task.values()) == [[0, 1], [0, 1]]  # each task's own iterations

    async with session_factory() as s:
        rows = (await s.execute(sa_text(
            "SELECT e.operation, e.prompt_name, e.prompt_version, e.prompt_hash, e.step,"
            " e.status, t.specialist FROM llm_usage_event e"
            " LEFT JOIN agent_task t ON t.id = e.agent_task_id"
            " WHERE e.agent_run_id = :r"), {"r": run_id})).all()
    assert len(rows) == len(agent.metas)
    assert all(r.status == "ok" and r.operation and r.prompt_hash for r in rows)
    research = [r for r in rows if r.operation == "research.turn"]
    assert len(research) == 4 and {r.specialist for r in research} == {"research"}
    assert sorted(r.step for r in research) == [0, 0, 1, 1]
    assert {(r.operation, r.prompt_name, r.prompt_version) for r in rows} == {
        (op.value, p.name, p.version) for op, p in expected.values()}


async def test_nothing_verified_states_the_gaps_the_fact_tools_reported_and_what_fdi_holds(
    session_factory, make_runtime, user_id, acme
) -> None:
    """#140: both fact calls returned a gap and nothing verified. The answer
    says what is absent -- as plain facts, never a figure -- and which Fiscal
    years and bases FDI does hold for the Company, instead of the bare
    "could not verify"."""
    agent = RoleAgent({
        "understand": [reply({"intent": "lookup", "company_names": [acme.name],
                              "fiscal_years": ["FY2023-24"], "basis": "standalone"})],
        "research": [
            call("get_financial_fact", concept="RFOGRS", fiscal_year="FY2023-24",
                 basis="standalone"),
            reply({"summary": "FDI holds no such fact", "claims": []}),
            # The one extra round verification adds when research found nothing.
            call("get_financial_fact", call_id="c2", concept="PATR", fiscal_year="FY2023-24",
                 basis="standalone"),
            reply({"summary": "still nothing", "claims": []}),
        ],
    })
    run_id = await _submit(session_factory, user_id,
                           "What was ACME's standalone revenue in FY2023-24?")
    assert await _runtime(make_runtime, agent).execute(run_id, 1) == "completed"

    assert "synthesize" not in agent.roles()  # nothing verified: no writer
    async with session_factory() as s:
        names = dict((await s.execute(sa_text(
            "SELECT tag, name FROM concept WHERE tag IN ('RFOGRS', 'PATR')"))).all())
    result = (await run_row(session_factory, run_id)).result
    answer = result["answer"]
    assert result["kind"] == "answer" and result["claims"] == []
    assert not result["policy_replaced"]
    assert "could not verify" not in answer
    assert f"No standalone {names['RFOGRS']} for {acme.name} in FY2023-24" in answer
    assert f"No standalone {names['PATR']} for {acme.name} in FY2023-24" in answer
    # Absence only: no figure beyond those the scope line prints (the
    # fixture's Company name carries digits).
    lead = answer.split("\n\n", 1)[0]
    assert unverified_figures(answer, [], allowed=figures_in(lead)) == []
    # What FDI holds for the Company: both Reports' Fiscal years (the
    # fixture's Reports record no bases, so none is listed).
    assert f"FDI holds FY2024-25 and FY2025-26 for {acme.name}." in answer


# --------------------------------------------------------------------------
# F-AN-7 / F-AN-8: relative periods and follow-up scope, read in code
# --------------------------------------------------------------------------


async def _follow_up(session_factory, user_id, question: str,
                     previous: dict[str, object] | None) -> str:
    """A run asked in an unpinned Conversation whose last answer was given
    `previous` as its scope (None: a first question)."""
    from fdi.modules.agents.repositories.conversations import ConversationRepository
    from fdi.modules.agents.runtime.runs import AgentRunService

    async with session_factory() as s:
        repo = ConversationRepository(s)
        conversation = await repo.create(user_id=user_id, title="follow-up")
        if previous is not None:
            await repo.add_message(conversation.id, role="user", kind="question",
                                   text="earlier question")
            await repo.add_message(conversation.id, role="assistant", kind="answer",
                                   text="earlier answer", scope=previous)
        submitted = await AgentRunService.submit(
            s, SupervisorGraph(), user_id=user_id, request=question, params={},
            base_budget=BIG_BUDGET, correlation_id=str(uuid.uuid4()),
            conversation_id=conversation.id)
        await s.commit()
    return submitted.run_id


def _nothing_found() -> list[object]:
    # The task's reply and the one extra round verification adds.
    return [reply({"claims": []}), reply({"claims": []})]


async def test_last_financial_year_is_the_latest_report_held_not_the_models_year(
    session_factory, make_runtime, user_id, acme
) -> None:
    """US-FAC-002: the model read "last financial year" as FY2023-24 from its
    own clock; FDI's latest Report of the Company is FY2025-26."""
    agent = RoleAgent({
        "understand": [reply({"intent": "lookup", "company_names": [acme.name],
                              "fiscal_years": ["FY2023-24"], "basis": "consolidated"})],
        "research": _nothing_found(),
    })
    run_id = await _follow_up(session_factory, user_id,
                              "how much profit did acme make last financial year after tax? "
                              "consolidated numbers pls", None)
    assert await _runtime(make_runtime, agent).execute(run_id, 1) == "completed"
    scope = (await run_row(session_factory, run_id)).result["scope"]
    assert scope["fiscal_years"] == ["FY2025-26"]
    assert "last financial year" in scope["period_note"]
    # The understand step is told today's date, the research what was read.
    understood = json.loads(str(agent.calls[0][1][1]["content"]))
    assert understood["today"] and understood["current_fiscal_year"].startswith("FY")
    research = json.loads(str(next(m for r, m, _ in agent.calls if r == "research")[1]
                               ["content"]))
    assert "last financial year" in research["scope"]


async def test_a_year_only_the_model_gave_is_not_researched(
    session_factory, make_runtime, user_id, acme
) -> None:
    """#137: nobody named FY2023-24; the scope reads the latest Report and
    says so."""
    agent = RoleAgent({
        "understand": [reply({"intent": "lookup", "company_names": [acme.name],
                              "fiscal_years": ["FY2023-24"], "basis": "consolidated"})],
        "research": _nothing_found(),
    })
    run_id = await _follow_up(session_factory, user_id, "acme's consolidated revenue", None)
    assert await _runtime(make_runtime, agent).execute(run_id, 1) == "completed"
    scope = (await run_row(session_factory, run_id)).result["scope"]
    assert scope["fiscal_years"] == ["FY2025-26"]
    assert "No year named" in scope["period_note"]


async def test_a_year_stated_in_an_earlier_turn_is_still_the_invitees(
    session_factory, make_runtime, user_id, acme
) -> None:
    from fdi.modules.agents.repositories.conversations import ConversationRepository
    from fdi.modules.agents.runtime.runs import AgentRunService

    async with session_factory() as s:
        repo = ConversationRepository(s)
        conversation = await repo.create(user_id=user_id, title="stated earlier")
        await repo.add_message(conversation.id, role="user", kind="question",
                               text=f"Did {acme.name} do well in FY25?")
        await repo.add_message(conversation.id, role="assistant", kind="answer", text="Yes.")
        submitted = await AgentRunService.submit(
            s, SupervisorGraph(), user_id=user_id, request="And what was acme's profit?",
            params={}, base_budget=BIG_BUDGET, correlation_id=str(uuid.uuid4()),
            conversation_id=conversation.id)
        await s.commit()
    agent = RoleAgent({
        "understand": [reply({"intent": "lookup", "company_names": [acme.name],
                              "fiscal_years": ["FY2024-25"], "basis": "consolidated"})],
        "research": _nothing_found(),
    })
    assert await _runtime(make_runtime, agent).execute(submitted.run_id, 1) == "completed"
    scope = (await run_row(session_factory, submitted.run_id)).result["scope"]
    assert scope["fiscal_years"] == ["FY2024-25"]


async def test_a_follow_up_carries_the_company_and_moves_back_a_year(
    session_factory, make_runtime, user_id, acme
) -> None:
    """US-MTN-004 turn 2: "What about the year before?" names no Company and
    no year; the previous answer's Company and basis carry over, the year
    moves back from FY2025-26."""
    agent = RoleAgent({"understand": [reply({"intent": "lookup"})],
                       "research": _nothing_found()})
    run_id = await _follow_up(session_factory, user_id, "What about the year before?", {
        "company_id": acme.company_id, "company_ids": [acme.company_id],
        "fiscal_years": ["FY2025-26"], "basis": "consolidated"})
    assert await _runtime(make_runtime, agent).execute(run_id, 1) == "completed"
    result = (await run_row(session_factory, run_id)).result
    assert result["kind"] == "answer"
    assert result["scope"]["company_ids"] == [acme.company_id]
    assert result["scope"]["fiscal_years"] == ["FY2024-25"]
    assert result["scope"]["basis"] == "consolidated"


async def test_a_clarification_the_carried_scope_settles_is_not_asked(
    session_factory, make_runtime, user_id, acme
) -> None:
    """US-MTN-004 turn 3: the Company was established earlier, yet the model
    asked back. The carried scope settles it: the turn is researched."""
    agent = RoleAgent({
        "understand": [reply({"intent": "needs_clarification", "fiscal_years": [],
                              "clarification": "Which company do you mean?"})],
        "research": _nothing_found(),
    })
    run_id = await _follow_up(session_factory, user_id, "Calculate the growth percentage.", {
        "company_id": acme.company_id, "company_ids": [acme.company_id],
        "fiscal_years": ["FY2024-25", "FY2025-26"], "basis": "consolidated"})
    assert await _runtime(make_runtime, agent).execute(run_id, 1) == "completed"
    result = (await run_row(session_factory, run_id)).result
    assert result["kind"] == "answer" and result["intent"] == "lookup"
    assert result["scope"]["company_ids"] == [acme.company_id]
    assert result["scope"]["fiscal_years"] == ["FY2024-25", "FY2025-26"]
    assert "research" in agent.roles()


async def test_a_named_company_settles_a_clarification_about_year_and_basis(
    session_factory, make_runtime, user_id, acme
) -> None:
    """US-AMB-002: "Show me Reliance's profit." resolves to one Company; the
    model asked for a year and basis. The latest Report is read instead, and
    the scope says which year it used."""
    agent = RoleAgent({
        "understand": [reply({"intent": "needs_clarification", "company_names": [acme.name],
                              "clarification": "Which fiscal year and basis?"})],
        "research": _nothing_found(),
    })
    run_id = await _follow_up(session_factory, user_id, "Show me the profit.", None)
    assert await _runtime(make_runtime, agent).execute(run_id, 1) == "completed"
    result = (await run_row(session_factory, run_id)).result
    assert result["kind"] == "answer" and result["intent"] == "lookup"
    assert result["scope"]["company_ids"] == [acme.company_id]
    assert result["scope"]["fiscal_years"] == ["FY2025-26"]
    assert result["scope"]["period_note"]


async def test_a_clarification_with_no_company_and_no_context_is_still_asked(
    session_factory, make_runtime, user_id, acme
) -> None:
    agent = RoleAgent({"understand": [reply({
        "intent": "needs_clarification", "clarification": "Which company do you mean?"})]})
    run_id = await _follow_up(session_factory, user_id, "What was the profit?", None)
    assert await _runtime(make_runtime, agent).execute(run_id, 1) == "completed"
    result = (await run_row(session_factory, run_id)).result
    assert result["kind"] == "clarification"
    assert result["answer"] == "Which company do you mean?"
    assert agent.roles() == ["understand"]


# --------------------------------------------------------------------------
# #139: a turn that answers or corrects is researched as one merged question
# --------------------------------------------------------------------------


@pytest.fixture
def spans() -> Iterator[InMemorySpanExporter]:
    exporter = InMemorySpanExporter()
    tracing.reset_tracing()
    tracing.configure_tracing(service="test", sample_ratio=1.0, exporter=exporter)
    yield exporter
    tracing.reset_tracing()


async def _converse(session_factory, make_runtime, user_id, conversation_id: str | None,
                    question: str, agent: RoleAgent) -> tuple[str, str]:
    """One more turn of an unpinned Conversation, posted and run as the API
    does: (conversation id, run id)."""
    from fdi.modules.agents.repositories.conversations import ConversationRepository
    from fdi.modules.agents.runtime.runs import AgentRunService

    async with session_factory() as s:
        repo = ConversationRepository(s)
        if conversation_id is None:
            conversation_id = (await repo.create(user_id=user_id, title="chat")).id
        submitted = await AgentRunService.submit(
            s, SupervisorGraph(), user_id=user_id, request=question, params={},
            base_budget=BIG_BUDGET, correlation_id=str(uuid.uuid4()),
            conversation_id=conversation_id)
        await repo.add_message(conversation_id, role="user", kind="question", text=question,
                               run_id=submitted.run_id)
        await s.commit()
    assert await _runtime(make_runtime, agent).execute(submitted.run_id, 1) == "completed"
    return conversation_id, submitted.run_id


def _sent(agent: RoleAgent, role: str) -> dict[str, object]:
    """The JSON the model was sent the first time `role` was called."""
    return dict(json.loads(str(next(m for r, m, _ in agent.calls if r == role)[1]["content"])))


async def test_the_issues_conversation_is_researched_as_one_question_about_both_companies(
    session_factory, make_runtime, user_id, store, spans
) -> None:
    """#139 (run 96a7533f): four turns to ask one question. The last was
    researched as "sorry its reliance industries.", TCS dropped, FY2023-24
    invented (#137)."""
    letters = uuid.uuid4().hex[:6].translate(str.maketrans("0123456789", "ghijklmnop"))
    tata = await seed_acme(session_factory, store, name=f"Tata{letters}")
    ril = await seed_acme(session_factory, store, name=f"Reliance{letters} Industries")
    async with session_factory() as s:
        # Names as people write them: the fixture's carry a code.
        for company_id, name in ((tata.company_id, f"Tata{letters} Limited"),
                                 (ril.company_id, f"Reliance{letters} Industries Limited")):
            await s.execute(sa_text("UPDATE company SET name = :n WHERE id = :id"),
                            {"n": name, "id": company_id})
        s.add(Company(id=str(uuid.uuid4()), cin=f"U{uuid.uuid4().hex[:20].upper()}",
                      name=f"Reliance{letters} Power Limited"))
        await s.commit()
    first = "Compare two companies' revenue from operations in their latest Fiscal year"
    typo = f"reliane{letters} industries"
    turns: list[tuple[str, dict[str, object]]] = [
        (first, {"intent": "needs_clarification",
                 "clarification": "Which two companies, consolidated or standalone?"}),
        (f"Tata{letters} and Reliance{letters}", {
            "intent": "lookup", "company_names": [f"Tata{letters}", f"Reliance{letters}"]}),
        (f"standalone revenue figures {typo}", {
            "intent": "lookup", "company_names": [typo], "basis": "standalone"}),
    ]
    conversation: str | None = None
    for question, understood in turns:
        agent = RoleAgent({"understand": [reply(understood)]})
        conversation, run_id = await _converse(session_factory, make_runtime, user_id,
                                               conversation, question, agent)
        assert (await run_row(session_factory, run_id)).result["kind"] == "clarification"
    last = f"sorry its reliance{letters} industries."
    # The live run's reading: only this turn's Company, a year nobody stated.
    agent = RoleAgent({
        "understand": [reply({"intent": "lookup", "fiscal_years": ["FY2023-24"],
                              "company_names": [f"reliance{letters} industries"]})],
        "research": _nothing_found(),
    })
    _, run_id = await _converse(session_factory, make_runtime, user_id, conversation, last,
                                agent)

    merged = (f"{first} (Tata{letters} and Reliance{letters}; "
              f"standalone revenue figures reliance{letters} industries)")
    row = await run_row(session_factory, run_id)
    scope = row.result["scope"]
    assert set(scope["company_ids"]) == {tata.company_id, ril.company_id}
    assert scope["fiscal_years"] == ["FY2025-26"]  # "latest", from the first turn (#137)
    assert scope["basis"] == "standalone"
    async with session_factory() as s:
        repo = AgentRunRepository(s)
        (planned,) = [e for e in await repo.events(run_id) if e.type == "plan.created"]
        descriptions = [t.description for t in await repo.tasks(run_id)]
        said = (await s.execute(sa_text(
            "SELECT text FROM conversation_message WHERE run_id = :r AND role = 'user'"),
            {"r": run_id})).scalar_one()
    (title,) = planned.payload["task_titles"]
    assert title.rstrip("….") and merged.startswith(title.rstrip("….")) and len(title) > len(last)
    assert merged in descriptions
    assert _sent(agent, "understand")["question"] == merged
    assert _sent(agent, "understand")["latest_message"] == last
    assert _sent(agent, "research")["question"] == merged
    # What the Invitee typed is stored, and shown, as typed.
    assert said == last and row.request == last
    # Traced: an attribute off the allow-list fails the run once tracing is on.
    merges = [sp.attributes["fdi.question.merged"] for sp in spans.get_finished_spans()
              if sp.attributes and "fdi.question.merged" in sp.attributes]
    assert merges == [False, True, True, True]


async def test_a_new_topic_after_a_clarification_is_not_merged(
    session_factory, make_runtime, user_id, acme
) -> None:
    conversation, _ = await _converse(
        session_factory, make_runtime, user_id, None,
        "Compare two companies' revenue from operations in their latest Fiscal year",
        RoleAgent({"understand": [reply({"intent": "needs_clarification",
                                         "clarification": "Which two companies?"})]}))
    question = f"What was {acme.name}'s net profit in FY2024-25?"
    agent = RoleAgent({
        "understand": [reply({"intent": "lookup", "company_names": [acme.name],
                              "fiscal_years": ["FY2024-25"]})],
        "research": _nothing_found(),
    })
    _, run_id = await _converse(session_factory, make_runtime, user_id, conversation, question,
                                agent)
    scope = (await run_row(session_factory, run_id)).result["scope"]
    assert scope["company_ids"] == [acme.company_id]
    assert scope["fiscal_years"] == ["FY2024-25"]
    assert _sent(agent, "understand")["question"] == question
    assert _sent(agent, "research")["task"] == question
