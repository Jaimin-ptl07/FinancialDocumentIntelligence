"""The one model-call policy (S10 #39, design §13.4): every Azure OpenAI call
-- the agents, the extractor, the semantic stage, the eval judge -- goes
through `ModelCallPolicy.call`, so a timeout or a rate limit is handled the
same way everywhere.

* **Per-call timeout** (`FDI_MODEL_TIMEOUT_SECONDS`), set on the SDK client.
  The SDK's own retries are OFF (`max_retries=0`): two retry layers multiply.
* **Retried:** 429 (rate limit), 5xx, timeouts, dropped connections -- with
  full-jitter exponential backoff (sleep uniform in [0, min(cap, base*2^n)]),
  and never sooner than the server's `Retry-After` / `retry-after-ms` when it
  sends one. A `Retry-After` longer than `FDI_MODEL_RETRY_AFTER_MAX_SECONDS`
  is not waited out: the call gives up at once, with the reason.
* **Never retried:** any other 4xx (a bad request stays bad), and anything
  that is not a transport/service error (a programming error is a bug).
* **Budget-aware:** an Agent run binds a `RetryBudget` (its snapshotted
  `max_model_retries`) for its calls; each retry spends one, and an empty
  budget gives up instead of retrying. Outside a run there is no run budget,
  only `max_attempts`.
* **A check before each request:** a caller may bind one (`before_each_send`).
  It runs after the wait, and what it raises ends the call as it is: a step
  that lost its lease meanwhile sends nothing more.
* **Usage for every attempt:** `attempts` is returned with the result's
  usage (`LlmCallUsage.attempts`) and recorded in the ledger; each failed
  attempt is logged and counted on the call's span.

Giving up raises `ModelCallFailed` -- not an openai exception, so no outer
layer (LangGraph's node retry policy) retries it again. Its message is one
line an Invitee can read: what failed and after how many attempts.

**What the call is** (LLM observability O1): every call states a
`CallMeta` (`fdi.shared.llm.call`); its operation goes on the span. The
call's trace and span ids come back in `CallInfo` -- and on
`ModelCallFailed`, with the model, deployment and time spent, so the
caller can write a `failed` row to the usage ledger for a call that
returned nothing.
"""

from __future__ import annotations

import json
import random
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Final, TypeVar

import httpx
import openai
import structlog

from fdi.observability import tracing
from fdi.shared.llm.call import CallMeta, ModelChoice, json_object
from fdi.shared.llm.pricing import LlmCallUsage, llm_cost_usd

log = structlog.get_logger(__name__)

T = TypeVar("T")

RATE_LIMITED: Final = "rate_limited"
TIMEOUT: Final = "timeout"
CONNECTION: Final = "connection"
SERVER_ERROR: Final = "server_error"


class ModelCallFailed(RuntimeError):
    """A model call that the policy gave up on. `reason` is one of
    rate_limited / timeout / connection / server_error / retry_after_too_long
    / retry_budget_exhausted; `attempts` how many were made."""

    def __init__(self, reason: str, attempts: int, detail: str = "", *, model: str = "",
                 deployment: str | None = None, duration_ms: int = 0,
                 trace_id: str | None = None, span_id: str | None = None) -> None:
        self.reason = reason
        self.attempts = attempts
        self.model = model
        self.deployment = deployment
        self.duration_ms = duration_ms
        self.trace_id = trace_id
        self.span_id = span_id
        message = f"model call failed ({reason}) after {attempts} attempt(s)"
        super().__init__(f"{message}: {detail}" if detail else message)

    def usage(self) -> LlmCallUsage:
        """The ledger's view of the failed call: no tokens (Azure does not
        bill a request it failed), the attempts made and the time spent."""
        return LlmCallUsage(model=self.model or "unknown", input_tokens=0, output_tokens=0,
                            duration_ms=self.duration_ms, attempts=self.attempts,
                            deployment=self.deployment, trace_id=self.trace_id,
                            span_id=self.span_id)


@dataclass(frozen=True)
class CallInfo:
    """What the policy knows about a call it completed: the requests it made
    and the ids of the call's `model.call` span (None when tracing is off)."""

    attempts: int
    trace_id: str | None = None
    span_id: str | None = None


@dataclass
class RetryBudget:
    """Model-call retries one Agent run may still spend. Thread-safe: an
    Agent run's model calls run in worker threads, in parallel tasks."""

    remaining: int
    spent: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def take(self) -> bool:
        with self._lock:
            if self.remaining <= 0:
                return False
            self.remaining -= 1
            self.spent += 1
            return True


# Bound by the agent runtime for a run's execution. contextvars propagate into
# asyncio.to_thread, so the synchronous client sees the run's budget.
_run_budget: ContextVar[RetryBudget | None] = ContextVar("fdi_model_retry_budget",
                                                         default=None)


def bind_retry_budget(budget: RetryBudget | None) -> object:
    """Bind a run's retry budget; returns the token for `reset_retry_budget`."""
    return _run_budget.set(budget)


def reset_retry_budget(token: object) -> None:
    _run_budget.reset(token)  # type: ignore[arg-type]


def current_retry_budget() -> RetryBudget | None:
    return _run_budget.get()


_before_send: ContextVar[Callable[[], None] | None] = ContextVar("fdi_model_before_send",
                                                                default=None)


@contextmanager
def before_each_send(check: Callable[[], None]) -> Iterator[None]:
    """Have `check` run just before every request this thread sends."""
    token = _before_send.set(check)
    try:
        yield
    finally:
        _before_send.reset(token)


def classify(exc: BaseException) -> str | None:
    """The retry reason for a transient failure; None when it must not be
    retried. Order matters: APITimeoutError IS an APIConnectionError."""
    if isinstance(exc, openai.APITimeoutError | httpx.TimeoutException | TimeoutError):
        return TIMEOUT
    if isinstance(exc, openai.RateLimitError):
        return RATE_LIMITED
    if isinstance(exc, openai.APIConnectionError | httpx.TransportError | ConnectionError):
        return CONNECTION
    if isinstance(exc, openai.APIStatusError):
        status = exc.status_code
        if status == 429:
            return RATE_LIMITED
        if status >= 500 or status in (408, 409):
            return SERVER_ERROR
    return None


def retry_after_seconds(exc: BaseException) -> float | None:
    """The server's requested wait: `retry-after-ms`, else `retry-after`
    (seconds; an HTTP date is ignored -- Azure sends seconds)."""
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)
    if headers is None:
        return None
    for name, scale in (("retry-after-ms", 0.001), ("retry-after", 1.0)):
        raw = headers.get(name)
        if raw is None:
            continue
        try:
            value: float = float(raw) * scale
        except (TypeError, ValueError):
            continue
        if value >= 0:
            return value
    return None


@dataclass(frozen=True)
class ModelCallPolicy:
    timeout_seconds: float = 60.0
    max_attempts: int = 4
    backoff_base_seconds: float = 1.0
    backoff_cap_seconds: float = 30.0
    retry_after_max_seconds: float = 60.0
    # Seams for tests: the clock's sleep and the jitter source.
    sleep: Callable[[float], None] = field(default=time.sleep, repr=False, compare=False)
    rand: Callable[[], float] = field(default=random.random, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")

    @staticmethod
    def from_settings(settings: object) -> ModelCallPolicy:
        return ModelCallPolicy(
            timeout_seconds=float(getattr(settings, "model_timeout_seconds", 60.0)),
            max_attempts=int(getattr(settings, "model_max_attempts", 4)),
            backoff_base_seconds=float(getattr(settings, "model_backoff_base_seconds", 1.0)),
            backoff_cap_seconds=float(getattr(settings, "model_backoff_cap_seconds", 30.0)),
            retry_after_max_seconds=float(getattr(settings, "model_retry_after_max_seconds",
                                                  60.0)),
        )

    def backoff(self, retry: int, retry_after: float | None) -> float:
        """The wait before retry number `retry` (1-based): full jitter over
        an exponential ceiling, never less than the server asked for."""
        ceiling = min(self.backoff_cap_seconds, self.backoff_base_seconds * 2 ** (retry - 1))
        wait: float = float(self.rand()) * ceiling
        if retry_after is not None:
            wait = max(wait, retry_after)
        return wait

    def call(self, fn: Callable[[], T], *, meta: CallMeta, model: str = "",
             deployment: str | None = None, source: str = "",
             request: ChatRequest | None = None,
             reply: Callable[[T], ChatReply] | None = None) -> tuple[T, CallInfo]:
        """Call `fn` under the policy; returns (its result, CallInfo).
        `meta` says what the call is; `request` what was sent and
        `reply(result)` what came back -- together they make the call's
        `model.call` span a full generation (O2, spec §5.2). Raises
        ModelCallFailed when it gives up, or the original exception when it
        is not retryable."""
        attempts = 0
        start = time.perf_counter()
        with tracing.span("model.call", _request_attributes(
                meta, request, model=model, source=source,
                timeout_s=self.timeout_seconds)) as s:
            trace_id, span_id = tracing.span_ids(s)
            if request is not None and tracing.content_enabled():
                tracing.content(s, "fdi.content.prompt", json.dumps(
                    list(request.messages), ensure_ascii=False, default=str))

            def failed(reason: str, detail: str) -> ModelCallFailed:
                tracing.set_attributes(s, {"fdi.status": FAILED, "fdi.error_kind": reason})
                return ModelCallFailed(
                    reason, attempts, detail, model=model, deployment=deployment,
                    duration_ms=int((time.perf_counter() - start) * 1000),
                    trace_id=trace_id, span_id=span_id)

            check = _before_send.get()
            while True:
                if check is not None:
                    check()
                attempts += 1
                try:
                    result = fn()
                except Exception as exc:
                    reason = classify(exc)
                    if reason is None:
                        tracing.set_attributes(s, {"fdi.model.attempts": attempts,
                                                   "fdi.status": FAILED,
                                                   "fdi.error_kind": error_kind(exc)})
                        raise
                    log.warning("model_call.attempt_failed", reason=reason, attempt=attempts,
                                source=source or None, operation=meta.operation.value,
                                error=type(exc).__name__)
                    tracing.set_attributes(s, {"fdi.model.attempts": attempts,
                                               "fdi.model.retry_reason": reason})
                    wait_hint = retry_after_seconds(exc)
                    if attempts >= self.max_attempts:
                        raise failed(reason, type(exc).__name__) from exc
                    if wait_hint is not None and wait_hint > self.retry_after_max_seconds:
                        raise failed("retry_after_too_long",
                                     f"server asked for {wait_hint:.0f}s") from exc
                    budget = _run_budget.get()
                    if budget is not None and not budget.take():
                        raise failed("retry_budget_exhausted", reason) from exc
                    self.sleep(self.backoff(attempts, wait_hint))
                    continue
                tracing.set_attributes(s, {"fdi.model.attempts": attempts, "fdi.status": OK})
                if reply is not None:
                    _record_reply(s, reply(result), meta)
                return result, CallInfo(attempts, trace_id, span_id)


# --------------------------------------------------------------------------
# The generation: what was asked and what came back (O2, spec §5.2)
# --------------------------------------------------------------------------

OK: Final = "ok"
FAILED: Final = "failed"

REPLY_TOOL_CALLS: Final = "tool_calls"
REPLY_CONTENT: Final = "content"
REPLY_EMPTY: Final = "empty"


@dataclass(frozen=True)
class ChatRequest:
    """What one chat completion sends, as its span describes it.
    `tools_offered` 0 means the model COULD NOT call a tool."""

    messages: Sequence[Mapping[str, object]] = ()
    tools_offered: int = 0
    tool_choice: str | None = None
    temperature: float = 0.0


@dataclass(frozen=True)
class ChatReply:
    """What one chat completion returned: Azure's ids for it, its tokens,
    and the reply itself (`content`, or the tool calls as JSON)."""

    input_tokens: int = 0
    output_tokens: int = 0
    response_model: str | None = None
    response_id: str | None = None
    finish_reason: str | None = None
    system_fingerprint: str | None = None
    tool_calls: int = 0
    content: str | None = None
    tool_calls_json: str | None = None

    @property
    def kind(self) -> str:
        if self.tool_calls:
            return REPLY_TOOL_CALLS
        return REPLY_CONTENT if self.content and self.content.strip() else REPLY_EMPTY


def error_kind(exc: BaseException) -> str:
    """A non-retryable failure as a fixed category (the message can quote
    the prompt)."""
    if isinstance(exc, openai.BadRequestError):
        return "bad_request"
    if isinstance(exc, openai.AuthenticationError | openai.PermissionDeniedError):
        return "auth"
    if isinstance(exc, openai.APIStatusError):
        return f"http_{exc.status_code}"
    return type(exc).__name__


def _request_attributes(meta: CallMeta, request: ChatRequest | None, *, model: str,
                        source: str, timeout_s: float) -> dict[str, object]:
    attrs: dict[str, object] = {
        "gen_ai.system": "azure_openai", "gen_ai.operation.name": "chat",
        "gen_ai.request.model": model or None, "fdi.usage_source": source or None,
        "fdi.operation": meta.operation.value, "fdi.model.timeout_s": timeout_s,
        "fdi.prompt.name": meta.prompt_name, "fdi.prompt.version": meta.prompt_version,
        "fdi.prompt.hash": meta.prompt_hash, "fdi.agent": meta.agent, "fdi.step": meta.step,
    }
    if meta.model is not None:
        attrs["fdi.model_config.version"] = meta.model.version
    if request is not None:
        attrs |= {"gen_ai.request.temperature": request.temperature,
                  "fdi.llm.tools_offered": request.tools_offered,
                  "fdi.llm.tool_choice": request.tool_choice}
    return attrs


def _record_reply(s: Any, r: ChatReply, meta: CallMeta) -> None:
    kind = r.kind
    attrs: dict[str, object] = {
        "gen_ai.usage.input_tokens": r.input_tokens,
        "gen_ai.usage.output_tokens": r.output_tokens,
        "gen_ai.response.model": r.response_model, "gen_ai.response.id": r.response_id,
        "gen_ai.response.finish_reasons": [r.finish_reason] if r.finish_reason else None,
        "fdi.azure.system_fingerprint": r.system_fingerprint,
        "fdi.llm.tool_calls": r.tool_calls, "fdi.llm.reply_kind": kind,
    }
    if meta.json_reply and kind != REPLY_TOOL_CALLS:
        # Parsed exactly as the caller will parse it: prose where a JSON
        # object was expected is a reply the caller drops.
        attrs["fdi.llm.json_ok"] = json_object(r.content) is not None
    tracing.set_attributes(s, attrs)
    answer = r.tool_calls_json if kind == REPLY_TOOL_CALLS else r.content
    if answer:
        tracing.content(s, "fdi.content.answer", answer)


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def chat_reply(resp: object) -> ChatReply:
    """A chat completion as its `model.call` span describes it (O2): tokens,
    what Azure says it served, and the reply. Read defensively -- a test's
    fake SDK reply may carry only some of it."""
    usage = getattr(resp, "usage", None)
    choices = getattr(resp, "choices", None) or []
    first = choices[0] if choices else None
    msg = getattr(first, "message", None)
    calls = list(getattr(msg, "tool_calls", None) or [])
    calls_json = json.dumps([
        {"id": getattr(c, "id", None), "name": getattr(c.function, "name", None),
         "arguments": getattr(c.function, "arguments", None)}
        for c in calls if getattr(c, "function", None) is not None],
        ensure_ascii=False) if calls else None
    return ChatReply(
        input_tokens=int(getattr(usage, "prompt_tokens", 0) or 0) if usage else 0,
        output_tokens=int(getattr(usage, "completion_tokens", 0) or 0) if usage else 0,
        response_model=_text(getattr(resp, "model", None)),
        response_id=_text(getattr(resp, "id", None)),
        finish_reason=_text(getattr(first, "finish_reason", None)),
        system_fingerprint=_text(getattr(resp, "system_fingerprint", None)),
        tool_calls=len(calls), content=_text(getattr(msg, "content", None)),
        tool_calls_json=calls_json)


def effective_model(meta: CallMeta, *, deployment: str, model: str) -> tuple[str, str, float]:
    """(deployment, model, temperature) a call runs with: the pinned model
    config's when `meta.model` is set (registry R2), else the client's own
    settings at temperature 0, exactly as before."""
    if meta.model is None:
        return deployment, model, 0.0
    return meta.model.deployment, meta.model.model, meta.model.temperature


def call_usage(resp: object, *, model: str, deployment: str, start: float, info: CallInfo,
               tool_calls: int = 0, choice: ModelChoice | None = None) -> LlmCallUsage:
    """A chat completion's ledger facts: tokens, time since `start`, the
    policy's attempts and span ids, and what Azure says it served (`model`
    is the build, e.g. gpt-4.1-2025-04-14; read defensively -- a test's fake
    SDK reply may not carry it)."""
    usage = getattr(resp, "usage", None)
    choices = getattr(resp, "choices", None) or []
    served = getattr(resp, "model", None)
    finish = getattr(choices[0], "finish_reason", None) if choices else None
    input_tokens = int(usage.prompt_tokens or 0) if usage else 0
    output_tokens = int(usage.completion_tokens or 0) if usage else 0
    cost_usd = None if choice is None else llm_cost_usd(
        input_tokens, output_tokens, choice.input_usd_per_mtok, choice.output_usd_per_mtok)
    return LlmCallUsage(
        model=model, input_tokens=input_tokens, output_tokens=output_tokens,
        duration_ms=int((time.perf_counter() - start) * 1000), attempts=info.attempts,
        deployment=deployment or None,
        model_version=served if isinstance(served, str) and served else None,
        finish_reason=finish if isinstance(finish, str) and finish else None,
        tool_calls=tool_calls, trace_id=info.trace_id, span_id=info.span_id,
        model_config_version=choice.version if choice else None, cost_usd=cost_usd,
    )
