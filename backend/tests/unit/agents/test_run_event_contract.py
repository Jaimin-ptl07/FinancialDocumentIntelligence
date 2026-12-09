"""The Run event payloads the Research chat draws inline (UX4, #85, ADR-0021):
the bounded helpers that fill them, and the contract the frontend's generated
types are built from (`fdi.modules.agents.routers.events`)."""

import json

import pytest
from pydantic import ValidationError

from fdi.api.v1.openapi import v1_openapi
from fdi.modules.agents.domain.runtime import (
    APPROVAL_TEXT_MAX_CHARS,
    TASK_TITLE_MAX_CHARS,
    TOOL_ARGS_MAX_CHARS,
    TOOL_PREVIEW_MAX_CHARS,
    EventType,
    approval_note,
    bounded,
    event,
    task_title,
    tool_argument_summary,
    tool_result_preview,
)
from fdi.modules.agents.routers.events import RUN_EVENT_PAYLOADS
from fdi.modules.agents.runtime.execution import task_completed_event, task_started_event

# --- the bounded helpers -----------------------------------------------------


def test_a_task_title_is_the_first_line_of_its_description_bounded() -> None:
    assert task_title("Find revenue\nand then the margin") == "Find revenue"
    assert task_title("  ") == ""
    long = task_title("word " * 100)
    assert len(long) == TASK_TITLE_MAX_CHARS and long.endswith("…")


def test_an_argument_summary_quotes_short_values_and_measures_long_text() -> None:
    summary = tool_argument_summary({
        "fiscal_year": "FY2025-26", "concept": "RFOGRS", "report_ids": ["a", "b", "c"],
        "limit": 5, "exact": True, "filters": {"basis": "consolidated"},
        "query": "x" * 200,
    })
    assert summary == ("concept=RFOGRS, exact=true, filters={…}, fiscal_year=FY2025-26, "
                       "limit=5, query=(200 chars), report_ids=[3]")


def test_a_draft_s_arguments_are_shown_only_as_their_shape() -> None:
    summary = tool_argument_summary({"title": "Revenue rose to 99,999 crore"},
                                    quote_text=False)
    assert summary == "title=(28 chars)"
    assert "99,999" not in summary


def test_an_argument_summary_is_bounded() -> None:
    summary = tool_argument_summary({f"k{i}": "v" * 40 for i in range(20)})
    assert len(summary) <= TOOL_ARGS_MAX_CHARS and summary.endswith("…")


def test_a_result_preview_is_structural() -> None:
    preview = tool_result_preview({
        "results": [{"text": "a page of the Report"}] * 4, "total": 4,
        "company": "ACME", "note": "A long passage of the Report " * 5,
        "fact": {"value": 1, "unit": "crore"},
    })
    assert preview == ("company: ACME; fact: 2 fields; note: text, 145 chars; "
                       "results: 4 items; total: 4")
    assert "passage" not in preview


def test_a_result_preview_leads_with_an_error_and_is_bounded() -> None:
    assert tool_result_preview({"error": "unknown concept", "x": 1}) == "error: unknown concept"
    assert len(tool_result_preview({"error": "e" * 1000})) <= TOOL_PREVIEW_MAX_CHARS
    many = tool_result_preview({f"k{i}": i for i in range(10)})
    assert many.endswith("+4 more")
    assert tool_result_preview([1, 2]) == "2 items"
    assert tool_result_preview("short") == "short"
    assert tool_result_preview("y" * 100) == "text, 100 chars"


def test_text_is_bounded_on_one_line() -> None:
    assert bounded("a\n  b", 10) == "a b"
    assert bounded(None, 10) is None
    assert len(bounded("z" * 500, APPROVAL_TEXT_MAX_CHARS) or "") == APPROVAL_TEXT_MAX_CHARS


def test_a_blank_note_is_no_note() -> None:
    assert approval_note(None) is None
    assert approval_note("   ") is None
    assert approval_note("  fine, go ahead ") == "fine, go ahead"


# --- the contract -------------------------------------------------------------


def _valid(ev: object) -> None:
    from fdi.modules.agents.domain.runtime import RunEvent

    assert isinstance(ev, RunEvent)
    RUN_EVENT_PAYLOADS[ev.type.value].model_validate(ev.payload)


def test_task_events_carry_the_agent_and_the_title() -> None:
    started = task_started_event("t1", "analytics", "Compute the margin\nfrom facts",
                                 key="k2")
    assert started.payload == {"task_id": "t1", "specialist": "analytics",
                               "agent": "analytics", "title": "Compute the margin",
                               "key": "k2"}
    _valid(started)
    done = task_completed_event("t1", "cancelled", specialist="analytics",
                                description="Compute the margin", error="stopped: x\nmore")
    assert done.payload["title"] == "Compute the margin"
    assert done.payload["error"] == "stopped: x more"
    _valid(done)


def test_the_runtime_s_tool_and_approval_events_fit_the_contract() -> None:
    shown = {"call_id": "c1", "task_id": "t1", "args": tool_argument_summary({"q": "x"})}
    _valid(event(EventType.TOOL_STARTED, tool="search", step=1001, agent="research", **shown))
    _valid(event(EventType.TOOL_COMPLETED, tool="search", step=1001, ok=True,
                 duration_ms=12, evidence=2, agent="research",
                 preview=tool_result_preview({"results": []}), **shown))
    _valid(event(EventType.APPROVAL_REQUESTED, approval_id="a1", action="run_extraction",
                 reason="r", impact=None, summary="cells=40", tool="run_extraction",
                 agent="extraction", call_id="c1", task_id="t1"))
    _valid(event(EventType.APPROVAL_DECIDED, approval_id="a1", decision="rejected",
                 note="too costly", action="run_extraction", decided_by="u1",
                 decided_by_email="a@b.c"))
    _valid(event(EventType.PLAN_CREATED, tasks=2, specialists=["analytics", "research"],
                 task_keys=["t1", "t2"], task_specialists=["research", "analytics"],
                 task_titles=["Find", "Compute"]))


def test_the_contract_refuses_an_unknown_or_missing_field() -> None:
    with pytest.raises(ValidationError):
        RUN_EVENT_PAYLOADS["tool.started"].model_validate(
            {"tool": "x", "step": 1, "call_id": "c", "args": "", "raw_arguments": "{}"})
    with pytest.raises(ValidationError):
        RUN_EVENT_PAYLOADS["approval.decided"].model_validate(
            {"approval_id": "a", "decision": "approved", "action": "x"})


def test_the_openapi_document_publishes_the_payloads() -> None:
    schemas = v1_openapi()["components"]["schemas"]
    for model in RUN_EVENT_PAYLOADS.values():
        assert model.__name__ in schemas
    tool = schemas["ToolCompletedPayload"]
    assert tool["additionalProperties"] is False
    assert {"call_id", "args", "preview", "duration_ms"} <= set(tool["required"])
    json.dumps(schemas)  # serialisable as committed
