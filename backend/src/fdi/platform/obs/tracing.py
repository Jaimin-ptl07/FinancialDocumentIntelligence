"""OpenTelemetry tracing, exported to the Sentry already in the deployment
(S10 #39, ADR-0015).

One trace follows a request across every hop -- API, Agent run, graph node,
specialist, tool, service, Postgres / Milvus / MinIO, model call -- so a slow
or failed investigation can be explained after the fact. Three pieces:

* **Context attributes.** `bind(run_id=..., task_id=..., ...)` puts the
  design's correlation attributes (design §13.5) into a contextvar, and a span
  processor stamps them on EVERY span started under it, auto-instrumented
  ones included (a SQL span inside a tool call carries the run, the task, the
  Company and the Invitee). The same ids are bound into structlog, so every
  log line carries them too. Workspace is not one: it is not a boundary.
* **No content by default.** `span(...)` takes only allow-listed attribute
  keys with scalar values. Prompts, answers, tool arguments and Report text
  go through `content(...)`, which is a no-op unless `FDI_TRACE_CONTENT` is
  on -- a debug switch, never on where Invitees are served.
* **Sampling.** Every span of an Agent run is sampled (runs are what need
  explaining); a configurable fraction of plain API requests is.

Export: when Sentry is active, Sentry's own span processor turns the
OpenTelemetry spans into Sentry transactions -- no collector service is added
to the deployment. With Sentry off, spans are still created (so the context
attributes reach the logs) and go nowhere. Tests pass an exporter.

This module is the only place that configures OpenTelemetry. Everything else
calls `span`, `bind`, `content` and `inject` / `extract`.
"""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Iterator, Mapping
from contextvars import ContextVar
from types import MappingProxyType
from typing import Any, Final

import structlog
from opentelemetry import context as otel_context
from opentelemetry import propagate, trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, Span, SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter
from opentelemetry.sdk.trace.sampling import (
    Decision,
    Sampler,
    SamplingResult,
    TraceIdRatioBased,
)
from opentelemetry.trace import Status, StatusCode
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

log = structlog.get_logger(__name__)

TRACER_NAME: Final = "fdi"

# The design's correlation attributes (§13.5), as span attribute keys. The
# keyword `bind` takes maps to the key; the log key is the keyword itself.
CONTEXT_KEYS: Final[Mapping[str, str]] = {
    "correlation_id": "fdi.correlation_id",
    "run_id": "fdi.agent_run_id",
    "task_id": "fdi.agent_task_id",
    "company_id": "fdi.company_id",
    "user_id": "fdi.invitee_id",
}

# Every other attribute a span may carry: identifiers, names, counts and
# timings. Nothing here can hold model or Report text.
SPAN_KEYS: Final = frozenset({
    *CONTEXT_KEYS.values(),
    "fdi.graph", "fdi.node", "fdi.specialist", "fdi.tool", "fdi.write_class",
    "fdi.tool.ok", "fdi.tool.error_kind", "fdi.evidence_count", "fdi.status",
    "fdi.stop_reason", "fdi.dispatch_version", "fdi.outcome", "fdi.path",
    "fdi.degraded", "fdi.k", "fdi.hits", "fdi.store", "fdi.operation", "fdi.bytes",
    "fdi.doc_id", "fdi.service", "fdi.usage_source",
    "gen_ai.system", "gen_ai.request.model", "gen_ai.usage.input_tokens",
    "gen_ai.usage.output_tokens", "fdi.model.attempts", "fdi.model.retry_reason",
    "fdi.model.timeout_s",
})

# Content keys, set only through `content()` and only when content tracing is
# on (FDI_TRACE_CONTENT, debug only).
CONTENT_KEYS: Final = frozenset({
    "fdi.content.prompt", "fdi.content.answer", "fdi.content.arguments",
    "fdi.content.result",
})
CONTENT_MAX_CHARS: Final = 4_000

_ids: ContextVar[Mapping[str, str]] = ContextVar("fdi_trace_ids",
                                                 default=MappingProxyType({}))
_lock = threading.Lock()
_state: dict[str, Any] = {"provider": None, "content": False, "instrumented": set()}


# --------------------------------------------------------------------------
# Context attributes
# --------------------------------------------------------------------------


def current_ids() -> Mapping[str, str]:
    """The correlation attributes bound in this context, by keyword."""
    return _ids.get()


@contextlib.contextmanager
def bind(**ids: str | None) -> Iterator[None]:
    """Bind correlation attributes for everything under this block: every
    span started here carries them, and so does every log line. None and ""
    are skipped -- an absent id stays absent, never becomes ""."""
    unknown = set(ids) - set(CONTEXT_KEYS)
    if unknown:
        raise ValueError(f"not a correlation attribute: {sorted(unknown)}")
    given = {k: str(v) for k, v in ids.items() if v}
    token = _ids.set({**_ids.get(), **given})
    with structlog.contextvars.bound_contextvars(**given):
        try:
            yield
        finally:
            _ids.reset(token)


class _ContextAttributes(SpanProcessor):
    """Stamps the bound correlation attributes on every span at start."""

    def on_start(self, span: Span, parent_context: otel_context.Context | None = None
                 ) -> None:
        for name, value in _ids.get().items():
            span.set_attribute(CONTEXT_KEYS[name], value)

    def on_end(self, span: ReadableSpan) -> None:
        pass

    def shutdown(self) -> None:
        pass

    def force_flush(self, timeout_millis: int = 30_000) -> bool:
        return True


# --------------------------------------------------------------------------
# Sampling
# --------------------------------------------------------------------------


class _FdiSampler(Sampler):
    """Agent-run work (an `agent.` span, or any span under a bound run id) is
    ALWAYS sampled -- even under an unsampled request, so a run submitted by
    a request that fell outside the ratio is still fully traced. Anything
    else follows its parent, and a root follows the trace-id ratio."""

    def __init__(self, ratio: float) -> None:
        self._ratio = TraceIdRatioBased(ratio)

    def should_sample(self, parent_context: otel_context.Context | None, trace_id: int,
                      name: str, kind: Any = None, attributes: Any = None,
                      links: Any = None, trace_state: Any = None) -> SamplingResult:
        if name.startswith("agent.") or "run_id" in _ids.get():
            return SamplingResult(Decision.RECORD_AND_SAMPLE, attributes, trace_state)
        parent = trace.get_current_span(parent_context).get_span_context()
        if parent.is_valid:
            decision = (Decision.RECORD_AND_SAMPLE if parent.trace_flags.sampled
                        else Decision.DROP)
            return SamplingResult(decision, attributes, trace_state)
        return self._ratio.should_sample(parent_context, trace_id, name, kind, attributes,
                                         links, trace_state)

    def get_description(self) -> str:
        return f"FdiSampler({self._ratio.get_description()})"


# --------------------------------------------------------------------------
# Setup
# --------------------------------------------------------------------------


def configure_tracing(*, service: str, sample_ratio: float = 0.1, sentry: bool = False,
                      content: bool = False, exporter: SpanExporter | None = None
                      ) -> TracerProvider:
    """Install the tracer provider for this process. First caller wins (the
    API process also imports the worker module, as with Sentry); tests reset
    with `reset_tracing()`.

    `sentry`: Sentry is active, so its span processor exports every sampled
    span. `exporter`: an extra exporter (tests: in-memory)."""
    with _lock:
        existing = _state["provider"]
        if existing is not None:
            return existing  # type: ignore[no-any-return]
        provider = TracerProvider(
            resource=Resource.create({"service.name": service}),
            sampler=_FdiSampler(sample_ratio))
        provider.add_span_processor(_ContextAttributes())
        if exporter is not None:
            provider.add_span_processor(SimpleSpanProcessor(exporter))
        if sentry:
            try:
                from sentry_sdk.integrations.opentelemetry import (
                    SentryPropagator,
                    SentrySpanProcessor,
                )

                provider.add_span_processor(SentrySpanProcessor())
                propagate.set_global_textmap(SentryPropagator())
            except Exception as exc:  # noqa: BLE001 -- tracing is an add-on
                log.warning("tracing.sentry_export_unavailable", error=repr(exc))
        trace.set_tracer_provider(provider)
        _state["provider"] = provider
        _state["content"] = content
        log.info("tracing.configured", service=service, sample_ratio=sample_ratio,
                 sentry=sentry, content=content)
        return provider


def setup_process_tracing(service: str, *, sentry_active: bool, celery: bool = False) -> bool:
    """Boot-time setup for an API or worker process: tracing is configured
    only when Sentry is active (Sentry is the export; with it off, spans
    would go nowhere). Settings that cannot be built (pytest collection)
    mean off. Returns whether tracing is on."""
    if not sentry_active:
        return False
    try:
        from fdi.platform.config import get_settings

        settings = get_settings()
        ratio, content_on = settings.trace_sample_ratio, settings.trace_content
    except Exception:  # noqa: BLE001 -- monitoring falls back to off, never blocks boot
        return False
    configure_tracing(service=service, sample_ratio=ratio, sentry=True, content=content_on)
    instrument_libraries(celery=celery)
    return True


def reset_tracing() -> None:
    """Tests only: forget the installed provider so the next configure wins.
    (OpenTelemetry's global provider can be set once per process; tracing
    here always goes through `_tracer()`, which reads this module's.)"""
    with _lock:
        provider = _state["provider"]
        if provider is not None:
            provider.shutdown()
        _state["provider"] = None
        _state["content"] = False


def _tracer() -> trace.Tracer:
    provider = _state["provider"]
    if provider is None:
        return trace.get_tracer(TRACER_NAME)
    return provider.get_tracer(TRACER_NAME)  # type: ignore[no-any-return]


def tracing_active() -> bool:
    return _state["provider"] is not None


def content_enabled() -> bool:
    return bool(_state["content"])


def instrument_fastapi(app: Any) -> None:
    """Server spans for every request (the API hop)."""
    if _state["provider"] is None:
        return
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

    FastAPIInstrumentor.instrument_app(app, tracer_provider=_state["provider"],
                                       excluded_urls="health,ready")


def instrument_libraries(*, celery: bool = False) -> None:
    """Client spans for Postgres (asyncpg under SQLAlchemy, psycopg under the
    checkpointer -- statement text, never parameters), httpx (Azure OpenAI
    and anything else over HTTP) and, in a worker, Celery. Idempotent."""
    provider = _state["provider"]
    if provider is None:
        return
    wanted: list[tuple[str, Any]] = []
    from opentelemetry.instrumentation.asyncpg import AsyncPGInstrumentor
    from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
    from opentelemetry.instrumentation.psycopg import PsycopgInstrumentor

    wanted += [("asyncpg", AsyncPGInstrumentor()),  # type: ignore[no-untyped-call]
               ("httpx", HTTPXClientInstrumentor()), ("psycopg", PsycopgInstrumentor())]
    if celery:
        from opentelemetry.instrumentation.celery import CeleryInstrumentor

        wanted.append(("celery", CeleryInstrumentor()))  # type: ignore[no-untyped-call]
    done: set[str] = _state["instrumented"]
    for name, instrumentor in wanted:
        if name in done:
            continue
        try:
            # capture_parameters stays off for asyncpg: parameters ARE content.
            instrumentor.instrument(tracer_provider=provider)
            done.add(name)
        except Exception as exc:  # noqa: BLE001 -- an add-on never blocks boot
            log.warning("tracing.instrument_failed", library=name, error=repr(exc))


# --------------------------------------------------------------------------
# Spans
# --------------------------------------------------------------------------


def _clean(attributes: Mapping[str, object]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in attributes.items():
        if value is None:
            continue
        if key not in SPAN_KEYS:
            raise ValueError(f"span attribute {key!r} is not allow-listed (tracing.SPAN_KEYS)")
        if not isinstance(value, (str, bool, int, float)):
            raise TypeError(f"span attribute {key!r} must be a scalar, not "
                            f"{type(value).__name__}")
        out[key] = value
    return out


@contextlib.contextmanager
def span(name: str, attributes: Mapping[str, object] | None = None, *,
         parent: otel_context.Context | None = None) -> Iterator[trace.Span]:
    """A span named `name` with allow-listed scalar attributes. An exception
    marks it errored (type only -- the message can hold content) and
    propagates."""
    tracer = _tracer()
    attrs = _clean(attributes or {})
    with tracer.start_as_current_span(name, context=parent, attributes=attrs,
                                      record_exception=False,
                                      set_status_on_exception=False) as s:
        try:
            yield s
        except BaseException as exc:
            s.set_status(Status(StatusCode.ERROR, type(exc).__name__))
            s.set_attribute("error.type", type(exc).__name__)
            raise


def span_ids(s: trace.Span) -> tuple[str | None, str | None]:
    """(trace_id, span_id) of a span, as lowercase hex (32 and 16 chars) --
    what the usage ledger stores to join a call to its trace. (None, None)
    when tracing is off and the span is the invalid no-op span."""
    ctx = s.get_span_context()
    if not ctx.is_valid:
        return None, None
    return trace.format_trace_id(ctx.trace_id), trace.format_span_id(ctx.span_id)


def set_attributes(s: trace.Span, attributes: Mapping[str, object]) -> None:
    """Add allow-listed attributes to a span already started."""
    for key, value in _clean(attributes).items():
        s.set_attribute(key, value)


def content(s: trace.Span, key: str, value: object) -> None:
    """Content on a span (a prompt, an answer, tool arguments) -- ONLY when
    content tracing is on (FDI_TRACE_CONTENT, debug). Otherwise nothing."""
    if key not in CONTENT_KEYS:
        raise ValueError(f"not a content key: {key!r}")
    if not _state["content"]:
        return
    text = value if isinstance(value, str) else repr(value)
    s.set_attribute(key, text[:CONTENT_MAX_CHARS])


# --------------------------------------------------------------------------
# Propagation across the queue
# --------------------------------------------------------------------------

_W3C = TraceContextTextMapPropagator()


def inject() -> str | None:
    """The current span's W3C traceparent, to store with queued work (an
    Agent run row) so the worker continues the submitting request's trace --
    whether the API's fast path or the relay published the message."""
    carrier: dict[str, str] = {}
    _W3C.inject(carrier)
    return carrier.get("traceparent")


def extract(traceparent: str | None) -> otel_context.Context | None:
    """The parent context a stored traceparent names (None if none)."""
    if not traceparent:
        return None
    return _W3C.extract({"traceparent": traceparent})
