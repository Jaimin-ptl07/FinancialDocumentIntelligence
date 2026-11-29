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
* **Usage for every attempt:** `attempts` is returned with the result's
  usage (`LlmCallUsage.attempts`) and recorded in the ledger; each failed
  attempt is logged and counted on the call's span.

Giving up raises `ModelCallFailed` -- not an openai exception, so no outer
layer (LangGraph's node retry policy) retries it again. Its message is one
line an Invitee can read: what failed and after how many attempts.
"""

from __future__ import annotations

import random
import threading
import time
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Final, TypeVar

import httpx
import openai
import structlog

from fdi.platform.obs import tracing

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

    def __init__(self, reason: str, attempts: int, detail: str = "") -> None:
        self.reason = reason
        self.attempts = attempts
        message = f"model call failed ({reason}) after {attempts} attempt(s)"
        super().__init__(f"{message}: {detail}" if detail else message)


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

    def call(self, fn: Callable[[], T], *, model: str = "", source: str = "",
             tokens: Callable[[T], tuple[int, int]] | None = None) -> tuple[T, int]:
        """Call `fn` under the policy; returns (its result, attempts made).
        `tokens(result)` gives (input, output) tokens for the call's span.
        Raises ModelCallFailed when it gives up, or the original exception
        when it is not retryable."""
        attempts = 0
        with tracing.span("model.call", {"gen_ai.system": "azure_openai",
                                         "gen_ai.request.model": model or None,
                                         "fdi.usage_source": source or None,
                                         "fdi.model.timeout_s": self.timeout_seconds}) as s:
            while True:
                attempts += 1
                try:
                    result = fn()
                except Exception as exc:
                    reason = classify(exc)
                    if reason is None:
                        tracing.set_attributes(s, {"fdi.model.attempts": attempts})
                        raise
                    log.warning("model_call.attempt_failed", reason=reason, attempt=attempts,
                                source=source or None, error=type(exc).__name__)
                    tracing.set_attributes(s, {"fdi.model.attempts": attempts,
                                               "fdi.model.retry_reason": reason})
                    wait_hint = retry_after_seconds(exc)
                    if attempts >= self.max_attempts:
                        raise ModelCallFailed(reason, attempts, type(exc).__name__) from exc
                    if wait_hint is not None and wait_hint > self.retry_after_max_seconds:
                        raise ModelCallFailed("retry_after_too_long", attempts,
                                              f"server asked for {wait_hint:.0f}s") from exc
                    budget = _run_budget.get()
                    if budget is not None and not budget.take():
                        raise ModelCallFailed("retry_budget_exhausted", attempts,
                                              reason) from exc
                    self.sleep(self.backoff(attempts, wait_hint))
                    continue
                tracing.set_attributes(s, {"fdi.model.attempts": attempts})
                if tokens is not None:
                    used_in, used_out = tokens(result)
                    tracing.set_attributes(s, {"gen_ai.usage.input_tokens": used_in,
                                               "gen_ai.usage.output_tokens": used_out})
                return result, attempts
