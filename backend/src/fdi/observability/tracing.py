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
* **Content only where it may go.** `span(...)` takes only allow-listed
  attribute keys with scalar values (or short bounded lists of identifiers).
  Prompts, answers, tool arguments and Report text go through
  `content(...)`, a no-op unless content tracing is on
  (`FDI_LLM_TRACE_CONTENT`, default on since LLM observability O2,
  ADR-0024). Content is meant for the self-hosted Langfuse only: Sentry's
  `before_send_transaction` scrubber (`fdi.observability.sentry`) deletes
  every `CONTENT_KEYS` key, so none of it is sent to Sentry.
* **Sampling.** Every span of an Agent run is sampled (runs are what need
  explaining); a configurable fraction of plain API requests is.

Export: when Sentry is active, Sentry's own span processor turns the
OpenTelemetry spans into Sentry transactions (content scrubbed). When
Langfuse is configured (O3, ADR-0024), `fdi.observability.langfuse`'s
processor exports the LLM-relevant spans, with content, over OTLP to the
self-hosted `fdi-obs` stack. Either one turns tracing on; with neither,
spans would go nowhere and tracing stays off. Tests pass an exporter.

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
    # LLM observability O2 (spec §5.6): the ids a trace is grouped by.
    "conversation_id": "fdi.conversation_id",
    "research_session_id": "fdi.research_session_id",
    "doc_id": "fdi.doc_id",
    "stage_run_id": "fdi.stage_run_id",
    "extraction_run_id": "fdi.extraction_run_id",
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
    # O2 (spec §5.2): a `model.call` is a full generation.
    "gen_ai.operation.name", "gen_ai.response.model", "gen_ai.response.id",
    "gen_ai.response.finish_reasons", "gen_ai.request.temperature",
    "fdi.prompt.name", "fdi.prompt.version", "fdi.prompt.hash", "fdi.agent", "fdi.step",
    "fdi.llm.tools_offered", "fdi.llm.tool_choice", "fdi.llm.tool_calls",
    "fdi.llm.reply_kind", "fdi.llm.json_ok", "fdi.error_kind",
    "fdi.azure.system_fingerprint", "fdi.model_config.version",
    # O2 (spec §5.3): context provenance -- which Evidence and Reports
    # entered a turn. Identifiers and counts only.
    "fdi.evidence_ids", "fdi.doc_ids", "fdi.result_chars", "fdi.result_truncated",
    "fdi.outside_scope", "fdi.approval",
    "fdi.retrieval.path", "fdi.top_pages",
    "fdi.context.rounds", "fdi.context.chars", "fdi.context.memory_claims",
    "fdi.memory.messages", "fdi.memory.claims", "fdi.memory.session_claims",
    "fdi.question.merged",
    "fdi.scope.companies", "fdi.scope.reports", "fdi.scope.restricted",
    "fdi.claims.checked", "fdi.claims.verified", "fdi.claims.unsupported",
    "fdi.claims.contradicted", "fdi.claims.inconclusive", "fdi.claims.failed_checks",
    "fdi.policy.replaced", "fdi.policy.offending", "fdi.answer.kind",
    # O4 (spec §5.6): roots for LLM work outside the agent runtime.
    "fdi.stage", "fdi.draft", "fdi.eval_item",
})

# A list attribute holds identifiers (Evidence ids, `doc_key:page`), never
# text: bounded in length and in each item's size.
LIST_MAX_ITEMS: Final = 50
LIST_ITEM_MAX_CHARS: Final = 128

# Content keys, set only through `content()` and only when content tracing is
# on (FDI_LLM_TRACE_CONTENT). Never sent to Sentry (ADR-0024).
CONTENT_KEYS: Final = frozenset({
    "fdi.content.prompt", "fdi.content.answer", "fdi.content.arguments",
    "fdi.content.result",
})
# Langfuse's own content properties (O3's mapper derives them from
# CONTENT_KEYS); the Sentry scrubber removes them too.
LANGFUSE_CONTENT_KEYS: Final = frozenset({
    "langfuse.observation.input", "langfuse.observation.output",
})
# Per content attribute (FDI_LLM_TRACE_CONTENT_MAX_CHARS): a longer value is
# cut and marked `[TRUNCATED n chars]`.
CONTENT_MAX_CHARS: Final = 200_000

_ids: ContextVar[Mapping[str, str]] = ContextVar("fdi_trace_ids",
                                                 default=MappingProxyType({}))
_lock = threading.Lock()
_state: dict[str, Any] = {"provider": None, "content": False,
                          "content_max_chars": CONTENT_MAX_CHARS, "instrumented": set()}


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


# LLM work outside the agent runtime (O4): each is a trace root that must be
# kept whole, whatever the Celery task or request around it sampled.
ALWAYS_SAMPLED: Final = frozenset({"stage.run", "extraction.run", "eval.judge"})


class _FdiSampler(Sampler):
    """Agent-run work (an `agent.` span, or any span under a bound run id) is
    ALWAYS sampled -- even under an unsampled request, so a run submitted by
    a request that fell outside the ratio is still fully traced. So are the
    roots of other LLM work (`ALWAYS_SAMPLED`, O4). Anything else follows
    its parent, and a root follows the trace-id ratio."""

    def __init__(self, ratio: float) -> None:
        self._ratio = TraceIdRatioBased(ratio)

    def should_sample(self, parent_context: otel_context.Context | None, trace_id: int,
                      name: str, kind: Any = None, attributes: Any = None,
                      links: Any = None, trace_state: Any = None) -> SamplingResult:
        if name.startswith("agent.") or name in ALWAYS_SAMPLED or "run_id" in _ids.get():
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
                      content: bool = False, content_max_chars: int = CONTENT_MAX_CHARS,
                      exporter: SpanExporter | None = None,
                      langfuse: SpanProcessor | None = None) -> TracerProvider:
    """Install the tracer provider for this process. First caller wins (the
    API process also imports the worker module, as with Sentry); tests reset
    with `reset_tracing()`.

    `sentry`: Sentry is active, so its span processor exports every sampled
    span. `langfuse`: the Langfuse span processor (O3,
    `fdi.observability.langfuse`), beside Sentry's. `content`: model prompts
    and replies, tool arguments (never sent to Sentry: its scrubber removes
    them). `exporter`: an extra exporter (tests: in-memory)."""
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
        if langfuse is not None:
            provider.add_span_processor(langfuse)
        trace.set_tracer_provider(provider)
        _state["provider"] = provider
        _state["content"] = content
        _state["content_max_chars"] = content_max_chars
        log.info("tracing.configured", service=service, sample_ratio=sample_ratio,
                 sentry=sentry, langfuse=langfuse is not None, content=content)
        return provider


def setup_process_tracing(service: str, *, sentry_active: bool, celery: bool = False) -> bool:
    """Boot-time setup for an API or worker process: tracing is configured
    when Sentry is active OR Langfuse is configured (O3) -- with neither,
    spans would go nowhere. Content is recorded only when Langfuse is there
    to receive it (or the debug switch asks). Settings that cannot be built
    (pytest collection) mean off. Returns whether tracing is on."""
    try:
        from fdi.core.config import get_settings
        from fdi.observability.langfuse import LangfuseConfig

        settings = get_settings()
        ratio = settings.trace_sample_ratio
        content_on, max_chars = content_settings(settings)
        langfuse = LangfuseConfig.from_settings(settings)
    except Exception:  # noqa: BLE001 -- monitoring falls back to off, never blocks boot
        return False
    if not sentry_active and langfuse is None:
        return False
    processor: SpanProcessor | None = None
    if langfuse is not None:
        try:
            from fdi.observability.langfuse import otlp_processor

            processor = otlp_processor(langfuse)
        except Exception as exc:  # noqa: BLE001 -- an add-on never blocks boot
            log.warning("tracing.langfuse_unavailable", error=repr(exc))
    if processor is None and not sentry_active:
        return False
    content_on = content_on and (processor is not None or bool(
        getattr(settings, "trace_content", False)))
    configure_tracing(service=service, sample_ratio=ratio, sentry=sentry_active,
                      content=content_on, content_max_chars=max_chars, langfuse=processor)
    instrument_libraries(celery=celery)
    return True


def content_settings(settings: object) -> tuple[bool, int]:
    """(content on, per-attribute cap) from Settings: `FDI_LLM_TRACE_CONTENT`
    (or the older debug switch `FDI_TRACE_CONTENT`) and
    `FDI_LLM_TRACE_CONTENT_MAX_CHARS`."""
    on = bool(getattr(settings, "llm_trace_content", True)) or bool(
        getattr(settings, "trace_content", False))
    return on, int(getattr(settings, "llm_trace_content_max_chars", CONTENT_MAX_CHARS))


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
        _state["content_max_chars"] = CONTENT_MAX_CHARS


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
    """Allow-listed keys only; scalar values, or a list/tuple of strings --
    identifiers, bounded to LIST_MAX_ITEMS items of LIST_ITEM_MAX_CHARS each
    (cut, not refused: a turn that read 300 Evidence still gets its span)."""
    out: dict[str, Any] = {}
    for key, value in attributes.items():
        if value is None:
            continue
        if key not in SPAN_KEYS:
            raise ValueError(f"span attribute {key!r} is not allow-listed (tracing.SPAN_KEYS)")
        if isinstance(value, (list, tuple)):
            if not all(isinstance(v, str) for v in value):
                raise TypeError(f"span attribute {key!r}: a list must hold strings only")
            out[key] = [v[:LIST_ITEM_MAX_CHARS] for v in value[:LIST_MAX_ITEMS]]
            continue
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


def root_context() -> otel_context.Context:
    """An empty context: `span(..., parent=root_context())` starts a NEW
    trace rather than a child of the current one (registry R4: one trace per
    eval item and side, so each child run is its own Langfuse trace)."""
    return otel_context.Context()


def span_ids(s: trace.Span) -> tuple[str | None, str | None]:
    """(trace_id, span_id) of a span, as lowercase hex (32 and 16 chars) --
    what the usage ledger stores to join a call to its trace. (None, None)
    when tracing is off and the span is the invalid no-op span."""
    ctx = s.get_span_context()
    if not ctx.is_valid:
        return None, None
    return trace.format_trace_id(ctx.trace_id), trace.format_span_id(ctx.span_id)


def current_trace_id() -> str | None:
    """The active span's trace id as 32 lowercase hex characters (what the
    usage ledger and Langfuse key a trace by), or None outside a span."""
    trace_id, _ = span_ids(trace.get_current_span())
    return trace_id


def set_attributes(s: trace.Span, attributes: Mapping[str, object]) -> None:
    """Add allow-listed attributes to a span already started."""
    for key, value in _clean(attributes).items():
        s.set_attribute(key, value)


def set_current(attributes: Mapping[str, object]) -> None:
    """Add allow-listed attributes to the CURRENT span (a node, a
    specialist's turn) from code that does not hold it. Nothing when no
    span is recording."""
    s = trace.get_current_span()
    if s.is_recording():
        set_attributes(s, attributes)


def content(s: trace.Span, key: str, value: object) -> None:
    """Content on a span (a prompt, an answer, tool arguments) -- ONLY when
    content tracing is on (FDI_LLM_TRACE_CONTENT). Otherwise nothing. A
    value longer than the cap is cut and marked `[TRUNCATED n chars]`."""
    if key not in CONTENT_KEYS:
        raise ValueError(f"not a content key: {key!r}")
    if not _state["content"]:
        return
    text = value if isinstance(value, str) else repr(value)
    cap: int = _state["content_max_chars"]
    if len(text) > cap:
        text = f"{text[:cap]}[TRUNCATED {len(text) - cap} chars]"
    s.set_attribute(key, text)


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
