"""The agents' tool registry (S7): permissions, write classes and argument
validation are enforced by the registry, as structured errors."""

from collections.abc import Mapping

import pytest
from pydantic import BaseModel

from fdi.core.agent_runtime import WriteClass
from fdi.pipeline.agent_tool_registry import (
    RESEARCH,
    VERIFICATION,
    RegisteredTool,
    ToolEnv,
    ToolResult,
    research_registry,
)


class _Session:
    def __init__(self) -> None:
        self.rolled_back = False

    async def rollback(self) -> None:
        self.rolled_back = True


def _env() -> ToolEnv:
    return ToolEnv(session=_Session(), store=object())  # type: ignore[arg-type]


class _NoArgs(BaseModel):
    pass


def _tool(name: str, write_class: WriteClass, run=None) -> RegisteredTool:  # type: ignore[no-untyped-def]
    async def ok(args: BaseModel, env: ToolEnv) -> ToolResult:
        return ToolResult({"ok": True}, ("d:s1",))

    return RegisteredTool(name=name, description="test", args=_NoArgs,
                          write_class=write_class, allowed=frozenset({RESEARCH}),
                          run=run or ok)


async def test_every_research_tool_is_read_only_and_named_as_the_design_names_it() -> None:
    reg = research_registry()
    names = {t.name for t in reg.for_specialist(RESEARCH)}
    assert names == {
        "resolve_company", "search_company_documents", "search_document_sections",
        "search_financial_tables", "get_document_page", "get_table_details",
        "get_note_references", "inspect_evidence", "get_financial_fact", "calculate_metric",
        "compare_concept_across_reports"}
    assert {t.write_class for t in reg.tools.values()} == {WriteClass.READ_ONLY}
    assert {t.name for t in reg.for_specialist(VERIFICATION)} < names


async def test_a_tool_the_specialist_may_not_use_is_refused() -> None:
    out = await research_registry().call(VERIFICATION, "search_company_documents",
                                         {"query": "x"}, _env())
    assert "not available to the verification agent" in str(out.error)


async def test_invalid_arguments_are_a_structured_error() -> None:
    out = await research_registry().call(RESEARCH, "get_financial_fact",
                                         {"concept": "RFOGRS", "fiscal_year": "2026",
                                          "extra": 1}, _env())
    assert out.arguments is None
    assert "invalid arguments" in str(out.error) and "fiscal_year" in str(out.error)
    assert "extra" in str(out.error)


async def test_no_write_tool_is_callable_or_offered() -> None:
    reg = research_registry()
    reg.register(_tool("delete_report", WriteClass.CONSEQUENTIAL_WRITE))
    reg.register(_tool("save_note", WriteClass.CONTROLLED_WRITE))
    for name in ("delete_report", "save_note"):
        out = await reg.call(RESEARCH, name, {}, _env())
        assert "agents may only read" in str(out.error)
    assert "delete_report" not in {
        s["function"]["name"] for s in reg.schemas_for(RESEARCH)}  # type: ignore[index]


async def test_unknown_tools_and_failing_tools_are_results_not_crashes() -> None:
    reg = research_registry()
    assert "unknown tool" in str((await reg.call(RESEARCH, "nope", {}, _env())).error)

    async def boom(args: BaseModel, env: ToolEnv) -> ToolResult:
        raise RuntimeError("store down")

    reg.register(_tool("flaky", WriteClass.READ_ONLY, boom))
    env = _env()
    out = await reg.call(RESEARCH, "flaky", {}, env)
    assert "RuntimeError: store down" in str(out.error)
    assert env.session.rolled_back  # type: ignore[attr-defined]


@pytest.mark.parametrize("schema_name", ["get_financial_fact", "calculate_metric"])
def test_schemas_are_closed_objects(schema_name: str) -> None:
    schema = next(s for s in research_registry().schemas_for(RESEARCH)
                  if s["function"]["name"] == schema_name)  # type: ignore[index]
    params = schema["function"]["parameters"]  # type: ignore[index]
    assert isinstance(params, Mapping) and params["additionalProperties"] is False
