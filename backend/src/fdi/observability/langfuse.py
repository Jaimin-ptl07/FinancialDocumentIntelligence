"""Export LLM-relevant spans to the self-hosted Langfuse (LLM observability
O3, spec docs/superpowers/specs/2026-12-02-llm-observability-design.md §5.4,
ADR-0024).

OpenTelemetry stays the only instrumentation API: this module adds one more
span processor beside Sentry's, wired up ONLY by
`fdi.observability.tracing.configure_tracing`. It

* **filters**: only the spans that explain model behaviour are exported
  (`RELEVANT`). SQL, HTTP, MinIO and Celery spans still go to Sentry, never
  to Langfuse;
* **maps** each kept span to Langfuse's OpenTelemetry properties (checked
  against Langfuse v4's docs, `integrations/native/opentelemetry`): the
  observation type, a readable name, input and output from the content
  attributes, the model, its parameters and usage, a level, and the rest as
  observation metadata. Langfuse v4 queries observations directly, so the
  trace-wide properties (trace name, user, session, tags, environment,
  release) go on EVERY exported span, not only the root;
* **re-roots** a kept span whose parent was not kept (an `agent.run` under
  the API request that submitted it; a model call under a Celery task), so
  every observation in Langfuse has its parent there too. The trace id is
  unchanged: the usage ledger still joins on it;
* **isolates** the application from Langfuse (D9): spans are batched in a
  bounded queue and exported from a background thread with a 5 s timeout.
  Langfuse down or slow costs a run nothing; the spans are dropped, counted,
  and logged at most once a minute.
"""

from __future__ import annotations

import base64
import json
import threading
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final

import structlog
from opentelemetry import context as otel_context
from opentelemetry.sdk.trace import ReadableSpan, Span, SpanProcessor
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter, SpanExportResult
from opentelemetry.trace import StatusCode

log = structlog.get_logger(__name__)

# The spans that explain a model's behaviour: the run and its structure, the
# model calls, the tools and retrieval that built their context, and the
# checks on what came back.
RELEVANT: Final = frozenset({
    "agent.run", "agent.node", "agent.specialist", "agent.tool", "model.call",
    "service.retrieval", "milvus.search", "verify.figures", "answer.policy",
    "stage.run", "extraction.run", "eval.judge",
})

# Span name -> Langfuse observation type (v4 accepts span, generation, event,
# embedding, agent, tool, chain, retriever, guardrail, evaluator).
OBSERVATION_TYPES: Final[Mapping[str, str]] = {
    "agent.run": "agent", "agent.node": "chain", "agent.specialist": "agent",
    "agent.tool": "tool", "model.call": "generation", "service.retrieval": "retriever",
    "milvus.search": "retriever", "verify.figures": "evaluator",
    "answer.policy": "guardrail", "stage.run": "chain", "extraction.run": "chain",
    "eval.judge": "evaluator",
}

# Content attributes become an observation's input and output, by kind.
_INPUT_KEYS: Final = ("fdi.content.prompt", "fdi.content.arguments")
_OUTPUT_KEYS: Final = ("fdi.content.answer", "fdi.content.result")
_CONTENT_PREFIX: Final = "fdi.content."

# What a session is, in order of preference (spec §4.1): a Conversation, a
# Research session, else the run, the Report or the Extraction run.
# An eval run's judge calls group by the eval run's id (its correlation id).
_SESSION_KEYS: Final = ("fdi.conversation_id", "fdi.research_session_id", "fdi.agent_run_id",
                        "fdi.extraction_run_id", "fdi.doc_id", "fdi.correlation_id")
# Trace-wide dimensions worth filtering on in Langfuse.
_TRACE_METADATA: Final = ("fdi.agent_run_id", "fdi.company_id", "fdi.correlation_id")

# The level an observation shows: a failure is an ERROR; these are WARNINGs.
_WARNINGS: Final[Mapping[str, object]] = {
    "fdi.llm.json_ok": False, "fdi.result_truncated": True, "fdi.policy.replaced": True,
    "fdi.outside_scope": True,
}

INGESTION_VERSION_HEADER: Final = "x-langfuse-ingestion-version"
TRACES_PATH: Final = "/api/public/otel/v1/traces"
FAILURE_LOG_INTERVAL_S: Final = 60.0


@dataclass(frozen=True)
class LangfuseConfig:
    """Where the spans go and how they are labelled."""

    host: str
    public_key: str
    secret_key: str
    environment: str = "local"
    release: str | None = None

    @property
    def endpoint(self) -> str:
        return self.host.rstrip("/") + TRACES_PATH

    def headers(self) -> dict[str, str]:
        token = base64.b64encode(f"{self.public_key}:{self.secret_key}".encode()).decode()
        # Version 4: new spans appear at once (without it, up to 10 minutes late).
        return {"Authorization": f"Basic {token}", INGESTION_VERSION_HEADER: "4"}

    @staticmethod
    def from_settings(settings: object) -> LangfuseConfig | None:
        """The configured Langfuse, or None when it is off (any of host,
        public key or secret key unset)."""
        host = getattr(settings, "langfuse_host", None)
        public = getattr(settings, "langfuse_public_key", None)
        secret = getattr(settings, "langfuse_secret_key", None)
        if not (host and public and secret):
            return None
        return LangfuseConfig(host=str(host), public_key=str(public), secret_key=str(secret),
                              environment=str(getattr(settings, "env", "local") or "local"),
                              release=getattr(settings, "release", None) or None)


# --------------------------------------------------------------------------
# Mapping (pure)
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class TraceInfo:
    """What every span of one trace shares: its name and tags. Taken from the
    trace's root span when it starts."""

    name: str
    tags: tuple[str, ...] = ()


def trace_info(name: str, attributes: Mapping[str, object]) -> TraceInfo:
    """A root span's trace name (`agent.supervisor`, `stage.semantic`, ...)
    and its tags."""
    graph = attributes.get("fdi.graph")
    if name == "agent.run" and graph:
        return TraceInfo(f"agent.{graph}", (f"graph:{graph}",))
    stage = attributes.get("fdi.stage")
    if name == "stage.run" and stage:
        return TraceInfo(f"stage.{stage}", (f"stage:{stage}",))
    if name == "eval.judge":
        return TraceInfo(name, ("eval",))
    return TraceInfo(name)


def observation_name(name: str, attributes: Mapping[str, object]) -> str:
    """What the observation is called in Langfuse: the node, tool or
    operation rather than the span's generic name."""
    picked = {
        "agent.node": attributes.get("fdi.node"),
        "agent.tool": attributes.get("fdi.tool"),
        "model.call": attributes.get("fdi.operation"),
        "agent.specialist": (f"{attributes.get('fdi.specialist')}:"
                             f"{attributes.get('fdi.operation')}"
                             if attributes.get("fdi.specialist") else None),
        "milvus.search": (f"milvus.{attributes.get('fdi.operation')}"
                          if attributes.get("fdi.operation") else None),
    }.get(name)
    return str(picked) if picked else name


def _text(value: object) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, Sequence):
        return json.dumps(list(value), default=str)
    return json.dumps(value, default=str)


def langfuse_attributes(name: str, attributes: Mapping[str, object], *,
                        trace: TraceInfo, environment: str, release: str | None,
                        failed: bool = False, error_type: str | None = None
                        ) -> dict[str, Any]:
    """The attributes a kept span is exported with: Langfuse's properties,
    then every `fdi.*` attribute as observation metadata. Content attributes
    become input/output only -- never metadata."""
    out: dict[str, Any] = {}
    # Trace-wide properties, on every span (Langfuse v4 queries observations).
    out["langfuse.trace.name"] = trace.name
    out["langfuse.environment"] = environment
    tags = [*trace.tags, f"env:{environment}"]
    out["langfuse.trace.tags"] = tags
    if release:
        out["langfuse.release"] = release
    user = attributes.get("fdi.invitee_id")
    if user:
        out["langfuse.user.id"] = str(user)
    session = next((attributes[k] for k in _SESSION_KEYS if attributes.get(k)), None)
    if session:
        out["langfuse.session.id"] = str(session)
    for key in _TRACE_METADATA:
        if attributes.get(key):
            out[f"langfuse.trace.metadata.{key.removeprefix('fdi.')}"] = str(attributes[key])

    # The observation.
    kind = OBSERVATION_TYPES.get(name, "span")
    out["langfuse.observation.type"] = kind
    for key in _INPUT_KEYS:
        if attributes.get(key):
            out["langfuse.observation.input"] = str(attributes[key])
            break
    for key in _OUTPUT_KEYS:
        if attributes.get(key):
            out["langfuse.observation.output"] = str(attributes[key])
            break
    if kind == "generation":
        model = attributes.get("gen_ai.response.model") or attributes.get("gen_ai.request.model")
        if model:
            out["langfuse.observation.model.name"] = str(model)
        params = {k: attributes[a] for k, a in (
            ("temperature", "gen_ai.request.temperature"), ("tool_choice", "fdi.llm.tool_choice"),
            ("tools_offered", "fdi.llm.tools_offered")) if attributes.get(a) is not None}
        if params:
            out["langfuse.observation.model.parameters"] = json.dumps(params)
        used_in = attributes.get("gen_ai.usage.input_tokens")
        used_out = attributes.get("gen_ai.usage.output_tokens")
        if used_in is not None or used_out is not None:
            out["langfuse.observation.usage_details"] = json.dumps(
                {"input": int(used_in or 0), "output": int(used_out or 0)})  # type: ignore[call-overload]
    if failed or attributes.get("fdi.status") == "failed":
        out["langfuse.observation.level"] = "ERROR"
        reason = attributes.get("fdi.error_kind") or error_type
        if reason:
            out["langfuse.observation.status_message"] = str(reason)
    elif any(attributes.get(k) == v for k, v in _WARNINGS.items()):
        out["langfuse.observation.level"] = "WARNING"

    # Everything else FDI knows about the span, as filterable metadata. The
    # `gen_ai.*` attributes stay as they are: Langfuse reads them too.
    for key, value in attributes.items():
        if key.startswith(_CONTENT_PREFIX) or value is None:
            continue
        if key.startswith("fdi."):
            out[f"langfuse.observation.metadata.{key.removeprefix('fdi.')}"] = _text(value)
        elif key.startswith("gen_ai."):
            out[key] = value
    return out


# --------------------------------------------------------------------------
# The span processor
# --------------------------------------------------------------------------


@dataclass
class ExportStats:
    """Counters for the operator (and the isolation test)."""

    exported: int = 0
    dropped: int = 0
    failed_batches: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def add(self, *, exported: int = 0, dropped: int = 0, failed: int = 0) -> None:
        with self._lock:
            self.exported += exported
            self.dropped += dropped
            self.failed_batches += failed


class _CountingExporter(SpanExporter):
    """Counts what reached Langfuse and what did not, and logs a failure at
    most once a minute -- a stopped Langfuse must not flood the logs."""

    def __init__(self, inner: SpanExporter, stats: ExportStats) -> None:
        self._inner = inner
        self._stats = stats
        self._last_log = 0.0

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        try:
            result = self._inner.export(spans)
        except Exception as exc:  # noqa: BLE001 -- an exporter failure is a drop, never a crash
            log.debug("langfuse.export_raised", error=repr(exc))
            result = SpanExportResult.FAILURE
        if result is SpanExportResult.SUCCESS:
            self._stats.add(exported=len(spans))
            return result
        self._stats.add(dropped=len(spans), failed=1)
        now = time.monotonic()
        if now - self._last_log >= FAILURE_LOG_INTERVAL_S:
            self._last_log = now
            log.warning("langfuse.export_failed", spans=len(spans),
                        dropped_total=self._stats.dropped)
        return result

    def shutdown(self) -> None:
        self._inner.shutdown()

    def force_flush(self, timeout_millis: int = 30_000) -> bool:
        return self._inner.force_flush(timeout_millis)


class LangfuseSpanProcessor(SpanProcessor):
    """Filters, maps and batches FDI's spans for Langfuse (see the module
    docstring). `batch=False` exports synchronously: tests only."""

    def __init__(self, exporter: SpanExporter, *, config: LangfuseConfig,
                 max_queue: int = 4096, schedule_delay_millis: int = 2_000,
                 export_timeout_millis: int = 5_000, batch: bool = True) -> None:
        self.config = config
        self.stats = ExportStats()
        counting = _CountingExporter(exporter, self.stats)
        self._next: SpanProcessor
        if batch:
            self._next = BatchSpanProcessor(
                counting, max_queue_size=max_queue, schedule_delay_millis=schedule_delay_millis,
                export_timeout_millis=export_timeout_millis,
                max_export_batch_size=min(512, max_queue))
        else:
            from opentelemetry.sdk.trace.export import SimpleSpanProcessor

            self._next = SimpleSpanProcessor(counting)
        self._lock = threading.Lock()
        self._open: set[int] = set()  # kept spans not yet ended, by span id
        self._traces: dict[int, tuple[int, TraceInfo]] = {}  # trace id -> (root span, info)

    def on_start(self, span: Span, parent_context: otel_context.Context | None = None
                 ) -> None:
        if span.name not in RELEVANT:
            return
        ctx = span.get_span_context()
        with self._lock:
            parent = span.parent
            rooted = parent is None or parent.span_id not in self._open
            self._open.add(ctx.span_id)
            if rooted and ctx.trace_id not in self._traces:
                self._traces[ctx.trace_id] = (ctx.span_id,
                                              trace_info(span.name, span.attributes or {}))

    def on_end(self, span: ReadableSpan) -> None:
        if span.name not in RELEVANT:
            return
        ctx = span.get_span_context()
        if ctx is None:
            return
        with self._lock:
            self._open.discard(ctx.span_id)
            parent = span.parent
            parent_kept = parent is not None and parent.span_id in self._open
            root = self._traces.get(ctx.trace_id)
            if root is not None and root[0] == ctx.span_id:
                del self._traces[ctx.trace_id]
        info = root[1] if root is not None else trace_info(span.name, span.attributes or {})
        try:
            self._next.on_end(self._view(span, info, keep_parent=parent_kept))
        except Exception as exc:  # noqa: BLE001 -- observability never breaks a run
            log.debug("langfuse.map_failed", span=span.name, error=repr(exc))
            self.stats.add(dropped=1)

    def _view(self, span: ReadableSpan, info: TraceInfo, *, keep_parent: bool
              ) -> ReadableSpan:
        attributes = dict(span.attributes or {})
        failed = span.status.status_code is StatusCode.ERROR
        mapped = langfuse_attributes(
            span.name, attributes, trace=info, environment=self.config.environment,
            release=self.config.release, failed=failed,
            error_type=str(attributes.get("error.type") or "") or None)
        return ReadableSpan(
            name=observation_name(span.name, attributes), context=span.get_span_context(),
            parent=span.parent if keep_parent else None, resource=span.resource,
            attributes=mapped, events=(), links=span.links, kind=span.kind,
            status=span.status, start_time=span.start_time, end_time=span.end_time,
            instrumentation_scope=span.instrumentation_scope)

    def shutdown(self) -> None:
        self._next.shutdown()

    def force_flush(self, timeout_millis: int = 30_000) -> bool:
        return self._next.force_flush(timeout_millis)


def otlp_processor(config: LangfuseConfig) -> LangfuseSpanProcessor:
    """The production processor: OTLP over HTTP to Langfuse, 5 s timeout."""
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

    exporter = OTLPSpanExporter(endpoint=config.endpoint, headers=config.headers(), timeout=5)
    return LangfuseSpanProcessor(exporter, config=config)
