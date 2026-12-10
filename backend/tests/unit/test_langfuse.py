"""The Langfuse span processor (LLM observability O3, fdi.observability.
langfuse): which spans reach Langfuse, how each maps onto Langfuse v4's
OpenTelemetry properties, that the parent chain survives the filter, and
that a dead Langfuse costs the application nothing.

The `langfuse.*` keys asserted here were checked against Langfuse v4's docs
(integrations/native/opentelemetry, "Property mapping") when the image was
pinned to 4.91.0. Re-check them when raising the pin."""

import json
import socket
import time
from collections.abc import Iterator

import pytest
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from fdi.observability import tracing
from fdi.observability.langfuse import (
    LangfuseConfig,
    LangfuseSpanProcessor,
    langfuse_attributes,
    otlp_processor,
    trace_info,
)

CONFIG = LangfuseConfig(host="http://langfuse-web:3000", public_key="pk-lf-1",
                        secret_key="sk-lf-1", environment="local", release="abc123")


@pytest.fixture
def exported() -> Iterator[InMemorySpanExporter]:
    """Tracing with ONLY the Langfuse processor (synchronous), content on."""
    sink = InMemorySpanExporter()
    tracing.reset_tracing()
    tracing.configure_tracing(service="test", sample_ratio=1.0, content=True,
                              langfuse=LangfuseSpanProcessor(sink, config=CONFIG, batch=False))
    yield sink
    tracing.reset_tracing()


def _supervisor_run() -> None:
    """A request submitting a run, the run with one node, one model call and
    one tool call -- plus the SQL and HTTP spans Langfuse must not see."""
    from opentelemetry import trace as otel

    raw = otel.get_tracer("raw")  # stands in for the auto-instrumentation
    with tracing.span("POST /ask"), tracing.bind(
            run_id="run-1", user_id="inv-1", conversation_id="conv-1", company_id="co-1"), \
            tracing.span("agent.run", {"fdi.graph": "supervisor"}):
        with tracing.span("agent.node", {"fdi.node": "understand"}), tracing.span(
                "model.call", {"fdi.operation": "understand", "gen_ai.request.model": "gpt-4.1",
                               "gen_ai.response.model": "gpt-4.1-2025-04-14",
                               "gen_ai.usage.input_tokens": 120,
                               "gen_ai.usage.output_tokens": 8,
                               "gen_ai.request.temperature": 0.0,
                               "fdi.llm.tool_choice": "none", "fdi.llm.tools_offered": 0,
                               "fdi.prompt.name": "understand", "fdi.prompt.version": 2,
                               "fdi.llm.json_ok": False, "fdi.status": "ok"}) as call:
            tracing.content(call, "fdi.content.prompt", '[{"role":"user","content":"Q?"}]')
            tracing.content(call, "fdi.content.answer", "prose, not JSON")
        with tracing.span("agent.node", {"fdi.node": "research"}), tracing.span(
                "agent.specialist", {"fdi.specialist": "research", "fdi.operation": "act"}), \
                tracing.span("agent.tool", {"fdi.tool": "search_company_documents",
                                            "fdi.evidence_ids": ["d1:passage:1"]}) as tool:
            tracing.content(tool, "fdi.content.arguments", '{"query": "revenue"}')
            tracing.content(tool, "fdi.content.result", '{"evidence": []}')
            with raw.start_as_current_span("SELECT agent_run", attributes={
                    "db.system": "postgresql"}):
                pass
            with raw.start_as_current_span("POST", attributes={"http.method": "POST"}):
                pass


def _by_name(sink: InMemorySpanExporter) -> dict[str, ReadableSpan]:
    return {s.name: s for s in sink.get_finished_spans()}


def test_langfuse_mapper(exported) -> None:
    _supervisor_run()
    finished = exported.get_finished_spans()
    # Filtered: no request, SQL or HTTP span; observations get readable names
    # (the node and its model call are both "understand").
    assert sorted((s.name, str((s.attributes or {})["langfuse.observation.type"]))
                  for s in finished) == [
        ("agent.run", "agent"), ("research", "chain"), ("research:act", "agent"),
        ("search_company_documents", "tool"), ("understand", "chain"),
        ("understand", "generation")]
    attrs = {n: dict(s.attributes or {}) for n, s in _by_name(exported).items()}
    attrs["understand"] = dict(next(  # the generation, not the node
        s for s in finished if (s.attributes or {}).get("langfuse.observation.type")
        == "generation").attributes or {})
    # Trace-wide properties on EVERY observation (Langfuse v4 queries them).
    for a in attrs.values():
        assert a["langfuse.trace.name"] == "agent.supervisor"
        assert a["langfuse.session.id"] == "conv-1"
        assert a["langfuse.user.id"] == "inv-1"
        assert a["langfuse.environment"] == "local"
        assert a["langfuse.release"] == "abc123"
        assert list(a["langfuse.trace.tags"]) == ["graph:supervisor", "env:local"]  # type: ignore[call-overload]
        assert a["langfuse.trace.metadata.agent_run_id"] == "run-1"
        # Content is input/output only: never a raw or metadata attribute.
        assert not [k for k in a if "content" in k], a
    tool = attrs["search_company_documents"]
    assert tool["langfuse.observation.input"] == '{"query": "revenue"}'
    assert tool["langfuse.observation.output"] == '{"evidence": []}'
    assert json.loads(str(tool["langfuse.observation.metadata.evidence_ids"])) == [
        "d1:passage:1"]


def test_the_generation_carries_model_usage_and_io(exported) -> None:
    _supervisor_run()
    (gen,) = [dict(s.attributes or {}) for s in exported.get_finished_spans()
              if (s.attributes or {}).get("langfuse.observation.type") == "generation"]
    assert gen["langfuse.observation.model.name"] == "gpt-4.1-2025-04-14"
    assert json.loads(str(gen["langfuse.observation.usage_details"])) == {
        "input": 120, "output": 8}
    assert json.loads(str(gen["langfuse.observation.model.parameters"])) == {
        "temperature": 0.0, "tool_choice": "none", "tools_offered": 0}
    assert gen["langfuse.observation.input"] == '[{"role":"user","content":"Q?"}]'
    assert gen["langfuse.observation.output"] == "prose, not JSON"
    assert gen["langfuse.observation.metadata.prompt.name"] == "understand"
    assert gen["langfuse.observation.metadata.prompt.version"] == "2"
    # Prose where JSON was expected: a WARNING the UI can filter on.
    assert gen["langfuse.observation.level"] == "WARNING"


def test_the_parent_chain_is_intact_and_the_run_is_a_root(exported) -> None:
    _supervisor_run()
    finished = exported.get_finished_spans()
    ids = {s.context.span_id for s in finished}
    (run,) = [s for s in finished if s.name == "agent.run"]
    # Its parent (the API request) is not exported: the run is the root.
    assert run.parent is None
    assert all(s.parent is not None and s.parent.span_id in ids
               for s in finished if s is not run)
    assert len({s.context.trace_id for s in finished}) == 1


def test_a_model_call_without_a_kept_parent_is_its_own_trace(exported) -> None:
    from opentelemetry import trace as otel

    with otel.get_tracer("raw").start_as_current_span("celery.run"), tracing.bind(
            run_id="r"), tracing.span("model.call", {"fdi.operation": "semantic.classify"}):
        pass
    (only,) = exported.get_finished_spans()
    assert only.name == "semantic.classify" and only.parent is None
    assert (only.attributes or {})["langfuse.trace.name"] == "model.call"


def test_failure_and_warning_levels() -> None:
    info = trace_info("agent.run", {"fdi.graph": "supervisor"})
    failed = langfuse_attributes("model.call", {"fdi.status": "failed",
                                                "fdi.error_kind": "rate_limited"},
                                 trace=info, environment="prod", release=None)
    assert failed["langfuse.observation.level"] == "ERROR"
    assert failed["langfuse.observation.status_message"] == "rate_limited"
    assert "langfuse.release" not in failed and failed["langfuse.environment"] == "prod"
    crashed = langfuse_attributes("agent.node", {}, trace=info, environment="local",
                                  release=None, failed=True, error_type="RuntimeError")
    assert crashed["langfuse.observation.status_message"] == "RuntimeError"
    for warn in ({"fdi.result_truncated": True}, {"fdi.policy.replaced": True},
                 {"fdi.outside_scope": True}):
        assert langfuse_attributes("agent.tool", warn, trace=info, environment="local",
                                   release=None)["langfuse.observation.level"] == "WARNING"
    plain = langfuse_attributes("agent.tool", {"fdi.result_truncated": False}, trace=info,
                                environment="local", release=None)
    assert "langfuse.observation.level" not in plain


def test_session_falls_back_from_conversation_to_research_session_to_run() -> None:
    info = trace_info("agent.run", {})

    def session(**attrs: str) -> object:
        return langfuse_attributes("agent.run", attrs, trace=info, environment="local",
                                   release=None).get("langfuse.session.id")

    assert session(**{"fdi.research_session_id": "rs", "fdi.agent_run_id": "r"}) == "rs"
    assert session(**{"fdi.agent_run_id": "r"}) == "r"
    assert session() is None


def test_config_headers_and_settings() -> None:
    from types import SimpleNamespace

    assert CONFIG.endpoint == "http://langfuse-web:3000/api/public/otel/v1/traces"
    headers = CONFIG.headers()
    assert headers["Authorization"] == "Basic cGstbGYtMTpzay1sZi0x"  # pk-lf-1:sk-lf-1
    assert headers["x-langfuse-ingestion-version"] == "4"
    assert LangfuseConfig.from_settings(SimpleNamespace(langfuse_host="h")) is None
    cfg = LangfuseConfig.from_settings(SimpleNamespace(
        langfuse_host="http://h:3000/", langfuse_public_key="p", langfuse_secret_key="s",
        env="prod", release=""))
    assert cfg is not None and cfg.environment == "prod" and cfg.release is None
    assert cfg.endpoint == "http://h:3000/api/public/otel/v1/traces"


def _closed_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_langfuse_down_costs_the_application_nothing() -> None:
    """The real OTLP exporter pointed at a closed port: spans are produced
    without delay, dropped in the background, counted -- and nothing raises."""
    config = LangfuseConfig(host=f"http://127.0.0.1:{_closed_port()}", public_key="p",
                            secret_key="s")
    processor = otlp_processor(config)
    tracing.reset_tracing()
    tracing.configure_tracing(service="test", sample_ratio=1.0, langfuse=processor)
    try:
        started = time.monotonic()
        for _ in range(20):
            with tracing.bind(run_id="r"), tracing.span("agent.run"), \
                    tracing.span("model.call", {"fdi.operation": "synthesize"}):
                pass
        assert time.monotonic() - started < 1.0  # export never blocks the caller
        processor.force_flush(30_000)
    finally:
        tracing.reset_tracing()
    assert processor.stats.dropped == 40 and processor.stats.exported == 0
    assert processor.stats.failed_batches >= 1
