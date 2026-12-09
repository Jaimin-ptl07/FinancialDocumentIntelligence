"""The one model-call policy (S10, fdi.infrastructure.llm.model_policy): what is retried,
how long it waits, when it gives up, and that every attempt is counted --
with a fake transport and a fake clock, no Azure."""

from decimal import Decimal

import httpx
import openai
import pytest

from fdi.infrastructure.llm.model_policy import (
    CallInfo,
    ModelCallFailed,
    ModelCallPolicy,
    RetryBudget,
    bind_retry_budget,
    classify,
    reset_retry_budget,
    retry_after_seconds,
)
from fdi.shared.llm.call import Operation, Prompt

_REQ = httpx.Request("POST", "https://example.openai.azure.com/chat/completions")
META = Prompt("test", 1, "a test prompt").meta(Operation.ASK_TURN)


def _status(code: int, headers: dict[str, str] | None = None) -> openai.APIStatusError:
    response = httpx.Response(code, headers=headers or {}, request=_REQ)
    cls = {429: openai.RateLimitError, 400: openai.BadRequestError,
           500: openai.InternalServerError, 401: openai.AuthenticationError,
           422: openai.UnprocessableEntityError}.get(code, openai.APIStatusError)
    return cls("boom", response=response, body=None)


class Script:
    """Raises the scripted exceptions in order, then returns "ok"."""

    def __init__(self, *failures: BaseException) -> None:
        self.failures = list(failures)
        self.calls = 0

    def __call__(self) -> str:
        self.calls += 1
        if self.failures:
            raise self.failures.pop(0)
        return "ok"


def _call(policy: ModelCallPolicy, fn: Script) -> tuple[str, int]:
    """(result, attempts) of one call under `policy`."""
    result, info = policy.call(fn, meta=META)
    assert isinstance(info, CallInfo)
    return result, info.attempts


def _policy(**kw: object) -> tuple[ModelCallPolicy, list[float]]:
    slept: list[float] = []
    defaults: dict[str, object] = {"max_attempts": 4, "backoff_base_seconds": 1.0,
                                   "backoff_cap_seconds": 30.0, "sleep": slept.append,
                                   "rand": lambda: 0.5}
    return ModelCallPolicy(**(defaults | kw)), slept  # type: ignore[arg-type]


def test_a_429_is_retried_after_the_servers_retry_after() -> None:
    policy, slept = _policy()
    fn = Script(_status(429, {"retry-after": "7"}), _status(429, {"retry-after-ms": "2500"}))
    assert _call(policy, fn) == ("ok", 3)
    # Full jitter (0.5 * 1s, 0.5 * 2s) never undercuts what the server asked for.
    assert slept == [7.0, 2.5]


def test_backoff_is_full_jitter_over_a_capped_exponential() -> None:
    policy, _ = _policy(rand=lambda: 1.0, backoff_cap_seconds=5.0)
    assert [policy.backoff(n, None) for n in (1, 2, 3, 4, 5)] == [1.0, 2.0, 4.0, 5.0, 5.0]
    zero, _ = _policy(rand=lambda: 0.0)
    assert zero.backoff(3, None) == 0.0


@pytest.mark.parametrize("failure", [
    _status(500), _status(503), _status(429), openai.APITimeoutError(request=_REQ),
    openai.APIConnectionError(request=_REQ), httpx.ReadTimeout("slow"), TimeoutError(),
])
def test_transient_failures_are_retried(failure: BaseException) -> None:
    policy, slept = _policy()
    assert _call(policy, Script(failure)) == ("ok", 2)
    assert len(slept) == 1


@pytest.mark.parametrize("failure", [_status(400), _status(401), _status(422)])
def test_a_request_error_is_never_retried(failure: BaseException) -> None:
    policy, slept = _policy()
    fn = Script(failure)
    with pytest.raises(type(failure)):
        _call(policy, fn)
    assert fn.calls == 1 and slept == []


def test_a_programming_error_is_never_retried() -> None:
    policy, slept = _policy()
    fn = Script(KeyError("bug"))
    with pytest.raises(KeyError):
        _call(policy, fn)
    assert fn.calls == 1 and slept == []


def test_it_gives_up_after_max_attempts_with_the_reason() -> None:
    policy, slept = _policy(max_attempts=3)
    fn = Script(*[_status(429)] * 5)
    with pytest.raises(ModelCallFailed) as err:
        _call(policy, fn)
    assert (err.value.reason, err.value.attempts, fn.calls) == ("rate_limited", 3, 3)
    assert len(slept) == 2
    assert "after 3 attempt(s)" in str(err.value)


def test_a_retry_after_longer_than_the_limit_is_not_waited_out() -> None:
    policy, slept = _policy(retry_after_max_seconds=60)
    with pytest.raises(ModelCallFailed) as err:
        _call(policy, Script(_status(429, {"retry-after": "600"})))
    assert err.value.reason == "retry_after_too_long" and slept == []


def test_a_runs_retry_budget_bounds_retries_across_calls() -> None:
    policy, _ = _policy()
    budget = RetryBudget(remaining=2)
    token = bind_retry_budget(budget)
    try:
        assert _call(policy, Script(_status(503))) == ("ok", 2)
        assert _call(policy, Script(_status(503))) == ("ok", 2)
        with pytest.raises(ModelCallFailed) as err:
            _call(policy, Script(_status(503)))
    finally:
        reset_retry_budget(token)
    assert err.value.reason == "retry_budget_exhausted"
    assert (budget.remaining, budget.spent) == (0, 2)


def test_the_retry_budget_does_not_leak_out_of_its_run() -> None:
    policy, _ = _policy()
    token = bind_retry_budget(RetryBudget(remaining=0))
    reset_retry_budget(token)
    assert _call(policy, Script(_status(503))) == ("ok", 2)  # no budget bound: max_attempts only


def test_classification_and_retry_after_parsing() -> None:
    assert classify(openai.APITimeoutError(request=_REQ)) == "timeout"
    assert classify(_status(429)) == "rate_limited"
    assert classify(_status(502)) == "server_error"
    assert classify(_status(404)) is None
    assert classify(ValueError()) is None
    assert retry_after_seconds(_status(429, {"retry-after": "3"})) == 3.0
    assert retry_after_seconds(_status(429, {"retry-after": "Wed, 21 Oct 2026 07:28:00 GMT"})) \
        is None
    assert retry_after_seconds(ValueError()) is None


def test_the_azure_clients_use_the_policy_and_report_attempts(monkeypatch) -> None:
    """Every Azure OpenAI client builds its SDK with retries off and the
    policy's timeout, and returns the attempts the policy made."""
    from types import SimpleNamespace

    import fdi.modules.agents.infrastructure.azure_agent as agent_mod

    made: dict[str, object] = {}
    failures = [_status(503)]

    class FakeSDK:
        def __init__(self, **kwargs: object) -> None:
            made.update(kwargs)
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

        def _create(self, **_: object) -> object:
            if failures:
                raise failures.pop(0)
            msg = SimpleNamespace(content="hi", tool_calls=None)
            return SimpleNamespace(choices=[SimpleNamespace(message=msg)],
                                   usage=SimpleNamespace(prompt_tokens=10, completion_tokens=2))

    monkeypatch.setattr(agent_mod, "AzureOpenAI", FakeSDK)
    policy, _ = _policy(timeout_seconds=42.0)
    client = agent_mod.AzureOpenAIAgentClient(endpoint="https://x", key="k", deployment="d",
                                              model="m", api_version="v", policy=policy)
    resp = client.complete([{"role": "user", "content": "q"}], [], meta=META)
    assert made["max_retries"] == 0 and made["timeout"] == 42.0
    assert resp.content == "hi"
    assert resp.usage is not None and resp.usage.attempts == 2


def test_a_failed_call_carries_what_the_ledger_needs() -> None:
    """#102: a call the policy gives up on is still a ledger row -- the
    exception carries the model, deployment, attempts and time spent, and
    its usage has no tokens (Azure does not bill a failed request)."""
    policy, _ = _policy(max_attempts=2)
    with pytest.raises(ModelCallFailed) as err:
        policy.call(Script(*[_status(503)] * 3), meta=META, model="gpt-4.1",
                    deployment="gpt41-prod")
    usage = err.value.usage()
    assert (usage.model, usage.deployment, usage.attempts) == ("gpt-4.1", "gpt41-prod", 2)
    assert (usage.input_tokens, usage.output_tokens) == (0, 0)
    assert usage.duration_ms >= 0


def test_the_call_reports_its_model_call_span_ids() -> None:
    """#102: the ids the ledger stores are the call's own `model.call` span,
    in the trace that was active -- on success and on failure alike."""
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    from fdi.observability import tracing

    exporter = InMemorySpanExporter()
    tracing.reset_tracing()
    tracing.configure_tracing(service="test", exporter=exporter)
    try:
        policy, _ = _policy(max_attempts=1)
        with tracing.span("agent.run") as root:
            _, info = policy.call(Script(), meta=META)
            with pytest.raises(ModelCallFailed) as err:
                policy.call(Script(_status(503)), meta=META)
        root_trace, _ = tracing.span_ids(root)
        calls = [s for s in exporter.get_finished_spans() if s.name == "model.call"]
        assert [(dict(s.attributes or {})["fdi.operation"]) for s in calls] == ["ask.turn"] * 2
        assert info.trace_id == root_trace and err.value.trace_id == root_trace
        assert [info.span_id, err.value.span_id] == [
            f"{s.context.span_id:016x}" for s in calls]
    finally:
        tracing.reset_tracing()



# ---------------------------------------------------------------------------
# O2 (#103): the `model.call` span is a full generation
# ---------------------------------------------------------------------------


def _completion(*, content: str | None = None, tool_calls: int = 0) -> object:
    from types import SimpleNamespace

    calls = [SimpleNamespace(id=f"c{i}", function=SimpleNamespace(
        name="search_company_documents", arguments='{"query": "revenue"}'))
        for i in range(tool_calls)] or None
    msg = SimpleNamespace(content=content, tool_calls=calls)
    return SimpleNamespace(
        id="chatcmpl-1", model="gpt-4.1-2025-04-14", system_fingerprint="fp_1",
        choices=[SimpleNamespace(message=msg, finish_reason="tool_calls" if calls else "stop")],
        usage=SimpleNamespace(prompt_tokens=120, completion_tokens=8))


def _traced_call(*, content_on: bool, resp: object, json_reply: bool = False,
                 tools_offered: int = 0) -> dict[str, object]:
    """The attributes of one traced `model.call` made through the policy."""
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    from fdi.infrastructure.llm.model_policy import ChatRequest, chat_reply
    from fdi.observability import tracing

    exporter = InMemorySpanExporter()
    tracing.reset_tracing()
    tracing.configure_tracing(service="test", exporter=exporter, content=content_on)
    try:
        policy, _ = _policy()
        meta = Prompt("research", 2, "find figures").meta(
            Operation.RESEARCH_TURN, agent="research", step=1, json_reply=json_reply)
        with tracing.span("agent.run"):  # agent work is always sampled
            policy.call(lambda: resp, meta=meta, model="gpt-4.1", source="agent",
                        request=ChatRequest(
                            messages=[{"role": "user", "content": "QUESTION"}],
                            tools_offered=tools_offered,
                            tool_choice="required" if tools_offered else "none"),
                        reply=chat_reply)
        (span,) = [s for s in exporter.get_finished_spans() if s.name == "model.call"]
        return dict(span.attributes or {})
    finally:
        tracing.reset_tracing()


def test_generation_attributes_describe_the_request_and_the_reply() -> None:
    attrs = _traced_call(content_on=False, resp=_completion(tool_calls=2), tools_offered=9)
    assert attrs["gen_ai.operation.name"] == "chat"
    assert attrs["gen_ai.response.model"] == "gpt-4.1-2025-04-14"
    assert attrs["gen_ai.response.id"] == "chatcmpl-1"
    assert list(attrs["gen_ai.response.finish_reasons"]) == ["tool_calls"]  # type: ignore[arg-type]
    assert attrs["gen_ai.request.temperature"] == 0.0
    assert (attrs["fdi.operation"], attrs["fdi.prompt.name"], attrs["fdi.prompt.version"]) == (
        "research.turn", "research", 2)
    assert attrs["fdi.prompt.hash"] == Prompt("research", 2, "find figures").hash
    assert (attrs["fdi.agent"], attrs["fdi.step"]) == ("research", 1)
    assert (attrs["fdi.llm.tools_offered"], attrs["fdi.llm.tool_choice"]) == (9, "required")
    assert (attrs["fdi.llm.tool_calls"], attrs["fdi.llm.reply_kind"]) == (2, "tool_calls")
    assert attrs["fdi.status"] == "ok"
    assert attrs["fdi.azure.system_fingerprint"] == "fp_1"
    assert "fdi.llm.json_ok" not in attrs  # a tool-call turn is not a JSON reply


def test_json_ok_flags_prose_where_json_was_expected() -> None:
    prose = _traced_call(content_on=False, json_reply=True,
                         resp=_completion(content="Revenue grew strongly."))
    assert prose["fdi.llm.json_ok"] is False and prose["fdi.llm.reply_kind"] == "content"
    fenced = _traced_call(content_on=False, json_reply=True,
                          resp=_completion(content='```json\n{"claims": []}\n```'))
    assert fenced["fdi.llm.json_ok"] is True
    empty = _traced_call(content_on=False, json_reply=True, resp=_completion(content=""))
    assert empty["fdi.llm.reply_kind"] == "empty" and empty["fdi.llm.json_ok"] is False
    free = _traced_call(content_on=False, resp=_completion(content="prose is fine"))
    assert "fdi.llm.json_ok" not in free


def test_content_off_means_no_content() -> None:
    attrs = _traced_call(content_on=False, resp=_completion(content="ANSWER"))
    assert not {k for k in attrs if k.startswith("fdi.content.")}


def test_content_on_records_the_prompt_and_the_answer() -> None:
    text = _traced_call(content_on=True, resp=_completion(content="ANSWER"))
    assert "QUESTION" in str(text["fdi.content.prompt"])
    assert text["fdi.content.answer"] == "ANSWER"
    calls = _traced_call(content_on=True, resp=_completion(tool_calls=1), tools_offered=1)
    assert "search_company_documents" in str(calls["fdi.content.answer"])


def test_a_failed_call_says_why_on_its_span() -> None:
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    from fdi.observability import tracing

    exporter = InMemorySpanExporter()
    tracing.reset_tracing()
    tracing.configure_tracing(service="test", exporter=exporter)
    try:
        policy, _ = _policy(max_attempts=2)
        with tracing.span("agent.run"):
            with pytest.raises(ModelCallFailed):
                policy.call(Script(*[_status(503)] * 2), meta=META)
            with pytest.raises(openai.BadRequestError):
                policy.call(Script(_status(400)), meta=META)
        gave_up, bad = (dict(s.attributes or {}) for s in exporter.get_finished_spans()
                        if s.name == "model.call")
        assert (gave_up["fdi.status"], gave_up["fdi.error_kind"]) == ("failed", "server_error")
        assert (bad["fdi.status"], bad["fdi.error_kind"]) == ("failed", "bad_request")
    finally:
        tracing.reset_tracing()


# ---------------------------------------------------------------------------
# Registry R2 (#118): the clients honour CallMeta.model
# ---------------------------------------------------------------------------


def _choice() -> object:
    from fdi.shared.llm.call import ModelChoice

    return ModelChoice(version=3, deployment="mini", model="gpt-4.1-mini", temperature=0.2,
                       input_usd_per_mtok=2.0, output_usd_per_mtok=8.0)


class _RecordingSDK:
    """A fake Azure SDK that records the kwargs of every create()."""

    def __init__(self, content: str = "ok") -> None:
        from types import SimpleNamespace

        self.kwargs: list[dict[str, object]] = []
        self._content = content
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs: object) -> object:
        from types import SimpleNamespace

        self.kwargs.append(kwargs)
        msg = SimpleNamespace(content=self._content, tool_calls=None)
        return SimpleNamespace(choices=[SimpleNamespace(message=msg)],
                               usage=SimpleNamespace(prompt_tokens=1_000_000,
                                                     completion_tokens=100_000))


def _clients() -> list[tuple[str, object, object]]:
    """(name, client, sdk) for the three Azure clients, SDK swapped for a fake."""
    from fdi.modules.agents.infrastructure.azure_agent import AzureOpenAIAgentClient
    from fdi.modules.documents.infrastructure.azure_semantic import AzureOpenAIClient
    from fdi.modules.extraction.infrastructure.azure_extractor import AzureOpenAIExtractorClient

    out = []
    for name, cls, content in (("agent", AzureOpenAIAgentClient, "hi"),
                               ("extractor", AzureOpenAIExtractorClient, "{}"),
                               ("semantic", AzureOpenAIClient, "OTHER")):
        policy, _ = _policy()
        client = cls(endpoint="https://x", key="k", deployment="d", model="m",
                     api_version="v", policy=policy)
        sdk = _RecordingSDK(content)
        client._sdk = sdk  # type: ignore[attr-defined]
        out.append((name, client, sdk))
    return out


def _invoke(name: str, client: object, meta: object) -> object:
    if name == "agent":
        return client.complete([{"role": "user", "content": "q"}], [], meta=meta)  # type: ignore[attr-defined]
    if name == "extractor":
        return client.extract(system="s", user="u", meta=meta)  # type: ignore[attr-defined]
    return client.classify("h", "t", meta=meta, system="s")  # type: ignore[attr-defined]


def test_client_uses_the_pinned_deployment_and_temperature() -> None:
    pinned = Prompt("test", 1, "a test prompt").meta(Operation.ASK_TURN, model=_choice())  # type: ignore[arg-type]
    for name, client, sdk in _clients():
        _invoke(name, client, META)
        _invoke(name, client, pinned)
        old, new = sdk.kwargs  # type: ignore[attr-defined]
        assert (old["model"], old["temperature"]) == ("d", 0), name
        assert (new["model"], new["temperature"]) == ("mini", 0.2), name


def test_usage_carries_cost_from_model_choice() -> None:
    pinned = Prompt("test", 1, "a test prompt").meta(Operation.ASK_TURN, model=_choice())  # type: ignore[arg-type]
    for name, client, _ in _clients():
        usage = _invoke(name, client, pinned).usage  # type: ignore[attr-defined]
        assert usage.cost_usd == Decimal("2.80000000"), name  # exact, 8 places (R3)
        assert usage.model_config_version == 3, name
        assert (usage.deployment, usage.model) == ("mini", "gpt-4.1-mini"), name
        plain = _invoke(name, client, META).usage  # type: ignore[attr-defined]
        assert (plain.cost_usd, plain.model_config_version) == (None, None), name
        assert (plain.deployment, plain.model) == ("d", "m"), name


def test_the_pinned_version_is_on_the_model_call_span() -> None:
    from dataclasses import replace

    from fdi.infrastructure.llm.model_policy import _request_attributes

    pinned = replace(META, model=_choice())  # type: ignore[arg-type]
    on = _request_attributes(pinned, None, model="m", source="agent", timeout_s=1.0)
    off = _request_attributes(META, None, model="m", source="agent", timeout_s=1.0)
    assert on["fdi.model_config.version"] == 3
    assert "fdi.model_config.version" not in off


def test_a_failed_pinned_call_reports_the_pinned_deployment() -> None:
    pinned = Prompt("test", 1, "a test prompt").meta(Operation.ASK_TURN, model=_choice())  # type: ignore[arg-type]
    from types import SimpleNamespace

    from fdi.modules.agents.infrastructure.azure_agent import AzureOpenAIAgentClient

    policy, _ = _policy(max_attempts=1)
    client = AzureOpenAIAgentClient(endpoint="https://x", key="k", deployment="d", model="m",
                                    api_version="v", policy=policy)

    def boom(**_: object) -> object:
        raise _status(503)

    client._sdk = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=boom)))  # type: ignore[assignment]
    with pytest.raises(ModelCallFailed) as err:
        client.complete([{"role": "user", "content": "q"}], [], meta=pinned)
    usage = err.value.usage()
    assert (usage.deployment, usage.model) == ("mini", "gpt-4.1-mini")
