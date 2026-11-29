"""Tracing (S10, fdi.platform.obs.tracing): correlation attributes reach every
span, nothing but allow-listed scalars can be put on one, content stays off
by default, and a stored traceparent continues the submitting trace."""

from collections.abc import Iterator

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from fdi.platform.obs import tracing


@pytest.fixture
def spans() -> Iterator[InMemorySpanExporter]:
    exporter = InMemorySpanExporter()
    tracing.reset_tracing()
    tracing.configure_tracing(service="test", sample_ratio=0.0, exporter=exporter)
    yield exporter
    tracing.reset_tracing()


def test_bound_ids_are_stamped_on_every_span_under_them(spans) -> None:
    with tracing.bind(run_id="r1", user_id="u1", company_id=None), \
            tracing.span("agent.run"), tracing.bind(task_id="t1"), tracing.span("agent.tool"):
        pass
    by_name = {s.name: dict(s.attributes or {}) for s in spans.get_finished_spans()}
    assert by_name["agent.tool"] == {"fdi.agent_run_id": "r1", "fdi.invitee_id": "u1",
                                     "fdi.agent_task_id": "t1"}
    assert "fdi.agent_task_id" not in by_name["agent.run"]
    assert "fdi.company_id" not in by_name["agent.run"]  # None stays absent


def test_bindings_unwind_and_reach_the_log_context(spans) -> None:
    import structlog

    with tracing.bind(run_id="r1"):
        assert structlog.contextvars.get_contextvars()["run_id"] == "r1"
        assert tracing.current_ids() == {"run_id": "r1"}
    assert tracing.current_ids() == {}
    assert "run_id" not in structlog.contextvars.get_contextvars()
    with pytest.raises(ValueError), tracing.bind(workspace_id="w"):  # not a boundary
        pass


def test_only_allow_listed_scalar_attributes_are_accepted(spans) -> None:
    with pytest.raises(ValueError), tracing.span("x", {"prompt": "the whole prompt"}):
        pass
    with pytest.raises(TypeError), tracing.span("x", {"fdi.tool": {"nested": 1}}):
        pass


def test_content_is_dropped_unless_debug_content_tracing_is_on(spans) -> None:
    with tracing.span("agent.tool") as s:
        tracing.content(s, "fdi.content.arguments", {"query": "secret report text"})
    (span,) = spans.get_finished_spans()
    assert "fdi.content.arguments" not in (span.attributes or {})

    tracing.reset_tracing()
    debug = InMemorySpanExporter()
    tracing.configure_tracing(service="t", exporter=debug, content=True)
    with tracing.span("agent.tool") as s:
        tracing.content(s, "fdi.content.arguments", "x" * 10_000)
    (span,) = debug.get_finished_spans()
    assert len(str((span.attributes or {})["fdi.content.arguments"])) == tracing.CONTENT_MAX_CHARS


def test_an_error_marks_the_span_with_its_type_only(spans) -> None:
    with pytest.raises(RuntimeError), tracing.span("agent.node"):
        raise RuntimeError("message with report text in it")
    (span,) = spans.get_finished_spans()
    assert span.status.description == "RuntimeError"
    assert (span.attributes or {})["error.type"] == "RuntimeError"
    assert not span.events  # no exception event: its message could hold content


def test_agent_work_is_always_sampled_plain_requests_by_ratio(spans) -> None:
    with tracing.span("GET /api/v1/companies"):  # ratio 0.0: dropped
        pass
    with tracing.span("agent.run"):
        pass
    with tracing.bind(run_id="r"), tracing.span("db.query"):
        pass
    assert sorted(s.name for s in spans.get_finished_spans()) == ["agent.run", "db.query"]


def test_a_run_under_an_unsampled_request_is_still_traced(spans) -> None:
    with tracing.span("POST /ask"):  # outside the ratio
        parent = tracing.inject()
        with tracing.span("SELECT"):  # follows its unsampled parent
            pass
    with tracing.span("agent.run", parent=tracing.extract(parent)), tracing.span("child"):
        pass
    assert sorted(s.name for s in spans.get_finished_spans()) == ["agent.run", "child"]


def test_a_stored_traceparent_continues_the_submitting_trace(spans) -> None:
    with tracing.span("agent.submit"):
        parent = tracing.inject()
    assert parent is not None and parent.startswith("00-")
    with tracing.span("agent.run", parent=tracing.extract(parent)):
        pass
    submit, run = sorted(spans.get_finished_spans(), key=lambda s: s.start_time or 0)
    assert run.context.trace_id == submit.context.trace_id
    assert run.parent is not None and run.parent.span_id == submit.context.span_id
    assert tracing.extract(None) is None


def test_unconfigured_tracing_is_a_no_op() -> None:
    tracing.reset_tracing()
    with tracing.bind(run_id="r"), tracing.span("agent.run", {"fdi.graph": "g"}) as s:
        tracing.set_attributes(s, {"fdi.outcome": "completed"})
    assert not tracing.tracing_active()
    assert tracing.setup_process_tracing("x", sentry_active=False) is False
