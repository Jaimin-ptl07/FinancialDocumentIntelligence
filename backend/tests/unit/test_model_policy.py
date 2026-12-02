"""The one model-call policy (S10, fdi.platform.model_policy): what is retried,
how long it waits, when it gives up, and that every attempt is counted --
with a fake transport and a fake clock, no Azure."""

import httpx
import openai
import pytest

from fdi.core.llm_call import Operation, Prompt
from fdi.platform.model_policy import (
    CallInfo,
    ModelCallFailed,
    ModelCallPolicy,
    RetryBudget,
    bind_retry_budget,
    classify,
    reset_retry_budget,
    retry_after_seconds,
)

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

    import fdi.platform.agent as agent_mod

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

    from fdi.platform.obs import tracing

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

