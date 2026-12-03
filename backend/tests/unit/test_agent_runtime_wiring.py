"""Wiring of the agent runtime that needs no database (S6): the checkpoint
connection string, the agent queue, the outbox publisher's message shapes,
and the `/ask` graph's budget profile."""

from urllib.parse import parse_qs, unquote, urlsplit

import pytest

from fdi.core.agent_runtime import Budget
from fdi.pipeline.agent_graphs import ASK_GRAPH, AskGraph, build_messages, default_graphs
from fdi.pipeline.ask import ASK_SYSTEM_PROMPT
from fdi.pipeline.outbox import OutboxPublisher
from fdi.platform.checkpoint import CHECKPOINT_SCHEMA, checkpoint_conninfo
from fdi.platform.db.notify import asyncpg_dsn


def test_the_checkpointer_connects_to_its_own_schema() -> None:
    info = checkpoint_conninfo("postgresql+asyncpg://u:p@db:5432/fdi")
    parts = urlsplit(info)
    assert parts.scheme == "postgresql" and parts.netloc == "u:p@db:5432"
    assert parts.path == "/fdi"
    options = unquote(parse_qs(parts.query)["options"][0])
    assert options == f"-c search_path={CHECKPOINT_SCHEMA}"


def test_existing_query_parameters_are_kept() -> None:
    info = checkpoint_conninfo("postgresql+asyncpg://u:p@db/fdi?sslmode=require")
    query = parse_qs(urlsplit(info).query)
    assert query["sslmode"] == ["require"] and "options" in query


def test_a_non_postgres_url_is_refused() -> None:
    with pytest.raises(ValueError):
        checkpoint_conninfo("sqlite:///x.db")


def test_the_listener_uses_asyncpgs_own_dsn() -> None:
    assert asyncpg_dsn("postgresql+asyncpg://u:p@db/fdi") == "postgresql://u:p@db/fdi"


class _Rec:
    def __init__(self) -> None:
        self.sent: list[tuple[list[object], dict[str, object]]] = []

    def apply_async(self, args, kwargs):  # type: ignore[no-untyped-def]
        self.sent.append((args, kwargs))


def test_the_outbox_publishes_each_topic_to_its_task() -> None:
    runs, jobs = _Rec(), _Rec()
    pub = OutboxPublisher(agent_run=runs, api_job=jobs)
    pub.publish("agent_run", {"run_id": "r1", "dispatch_version": 3, "correlation_id": "c"})
    pub.publish("api_job", {"job_id": "j1", "correlation_id": "c"})
    assert runs.sent == [(["r1", 3], {"correlation_id": "c"})]
    assert jobs.sent == [(["j1"], {"correlation_id": "c"})]
    with pytest.raises(ValueError):
        pub.publish("nope", {})


def test_asks_rounds_are_its_step_budget_and_it_has_its_own_tool_cap() -> None:
    graph = AskGraph(max_tool_calls=25)
    base = Budget(max_steps=12, max_tool_calls_per_task=8)
    assert graph.budget(base, {}).max_steps == 5
    assert graph.budget(base, {"max_rounds": 9}).max_steps == 9
    assert graph.budget(base, {"max_rounds": 99}).max_steps == 12
    assert graph.budget(base, {}).max_tool_calls_per_task == 25
    # S7: the supervisor serves /ask; S6's `ask` stays for runs queued before;
    # S8: `research_report` writes a Research report from a session.
    assert set(default_graphs()) == {ASK_GRAPH, "supervisor", "research_report"}


def test_messages_are_rebuilt_in_the_loops_order() -> None:
    class Row:
        def __init__(self, result: object) -> None:
            self.result = result

    rounds = [{"step": 0, "calls": [{"id": "a", "name": "search", "arguments": {"q": 1}},
                                    {"id": "b", "name": "get_tables", "arguments": {}}]}]
    msgs = build_messages("Q?", rounds, {(0, "a"): Row({"r": 1})},  # type: ignore[arg-type]
                          system=ASK_SYSTEM_PROMPT)
    assert msgs[0] == {"role": "system", "content": ASK_SYSTEM_PROMPT}
    assert msgs[1] == {"role": "user", "content": "Q?"}
    assert msgs[2]["role"] == "assistant"
    assert [m["tool_call_id"] for m in msgs[3:]] == ["a", "b"]
    assert msgs[3]["content"] == '{"r": 1}'
    assert "not made" in str(msgs[4]["content"])  # a call the run stopped before



async def test_invalid_llm_overrides_reject_an_eval_run(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """Registry R2: an `llm_eval` run whose override ids are not matching
    drafts is rejected (RunRejected -> the run fails), never run on live."""
    from types import SimpleNamespace

    import pytest

    from fdi.pipeline import agent_runs
    from fdi.pipeline.agent_runs import AgentRunService, RunRejected

    class _Jobs:
        def __init__(self, _s: object) -> None: ...

        async def get(self, _job_id: str) -> object:
            return SimpleNamespace(kind=agent_runs.LLM_EVAL_JOB)

    class _Registry:
        async def pin_with_overrides(self, _o: object) -> object:
            raise ValueError("p1 is not a draft of prompt ask")

    monkeypatch.setattr(agent_runs, "JobRepository", _Jobs)
    service = AgentRunService.__new__(AgentRunService)
    service._deps = SimpleNamespace(registry=_Registry())  # type: ignore[assignment]
    run = SimpleNamespace(id="r1", versions=None, api_job_id="j1", graph="ask", params={
        "llm_overrides": {"prompt_ids": {"ask": "p1"}, "model_ids": {}}})
    with pytest.raises(RunRejected, match="invalid llm_overrides"):
        await service._pin(object(), run)  # type: ignore[arg-type]
