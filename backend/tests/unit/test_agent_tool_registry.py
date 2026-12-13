"""The agents' tool registry (S7/S8): permissions, write classes, Approval
gates and argument validation are enforced by the registry, as structured
errors -- never by a prompt."""

from collections.abc import Mapping

import pytest
from pydantic import BaseModel

from fdi.modules.agents.domain.runtime import WriteClass
from fdi.modules.agents.tools.registry import (
    ANALYTICS,
    COMPARISON,
    EXTRACTION,
    REPORTING,
    RESEARCH,
    VERIFICATION,
    Gate,
    RegisteredTool,
    ToolEnv,
    ToolResult,
    research_registry,
)
from fdi.modules.research.tools.specialists import agent_registry


class _Session:
    def __init__(self) -> None:
        self.rolled_back = False

    async def rollback(self) -> None:
        self.rolled_back = True


def _env() -> ToolEnv:
    return ToolEnv(session=_Session(), store=object())  # type: ignore[arg-type]


class _NoArgs(BaseModel):
    pass


def _tool(name: str, write_class: WriteClass, run=None, gate=None) -> RegisteredTool:  # type: ignore[no-untyped-def]
    async def ok(args: BaseModel, env: ToolEnv) -> ToolResult:
        return ToolResult({"ok": True}, ("d:s1",))

    return RegisteredTool(name=name, description="test", args=_NoArgs,
                          write_class=write_class, allowed=frozenset({RESEARCH}),
                          run=run or ok, gate=gate)


def _names(specialist: str) -> set[str]:
    return {t.name for t in agent_registry().for_specialist(specialist)}


async def test_every_research_tool_is_read_only_and_named_as_the_design_names_it() -> None:
    reg = research_registry()
    names = {t.name for t in reg.for_specialist(RESEARCH)}
    assert names == {
        "resolve_company", "search_company_documents", "search_document_sections",
        "search_financial_tables", "get_document_page", "get_table_details",
        "get_note_references", "inspect_evidence", "find_concepts", "get_financial_fact",
        "calculate_metric", "calculate_formula", "compare_concept_across_reports"}
    assert {t.write_class for t in reg.tools.values()} == {WriteClass.READ_ONLY}
    assert {t.name for t in reg.for_specialist(VERIFICATION)} < names


def test_every_role_that_states_figures_can_compute_them() -> None:
    """Story 28 moved Metrics to the Analytics agent, but a lookup ("TCS's
    net profit margin") runs one Research task, which then answered with the
    margin's inputs (F-AN-6): the Research agent computes through FDI's tools
    again. Verification still recomputes to reconcile."""
    for specialist in (RESEARCH, ANALYTICS, VERIFICATION):
        assert {"calculate_metric", "calculate_formula"} <= _names(specialist)


def test_each_specialist_has_exactly_its_role_s_tools() -> None:
    """Story 25 (design §4.3-§4.7): extraction -> schemas and extraction;
    analytics -> facts and Metrics; comparison -> facts, comparability and
    cross-document retrieval; reporting -> its session and its report."""
    assert _names(EXTRACTION) == {
        "list_extraction_schemas", "get_extraction_schema", "add_extraction_field",
        "plan_extraction", "run_extraction", "get_extracted_values"}
    assert _names(ANALYTICS) == {
        "list_metrics", "calculate_metric", "calculate_formula", "find_concepts",
        "get_financial_fact", "compare_concept_across_reports", "get_table_details",
        "inspect_evidence"}
    assert _names(COMPARISON) == {
        "compare", "list_metrics", "find_concepts", "get_financial_fact", "calculate_formula",
        "compare_concept_across_reports",
        "resolve_company", "search_company_documents", "search_financial_tables",
        "get_table_details", "inspect_evidence"}
    assert _names(REPORTING) == {"read_research_session", "save_research_report"}
    # The Reporting agent cannot reach for unverified material (story 24).
    assert not any(n.startswith("search") for n in _names(REPORTING))


def test_writes_are_classified_and_only_the_s8_registry_admits_them() -> None:
    reg = agent_registry()
    writes = {n: t.write_class for n, t in reg.tools.items()
              if t.write_class is not WriteClass.READ_ONLY}
    assert writes == {"add_extraction_field": WriteClass.CONTROLLED_WRITE,
                      "run_extraction": WriteClass.CONTROLLED_WRITE,
                      "save_research_report": WriteClass.CONTROLLED_WRITE}
    assert reg.tools["run_extraction"].gate is not None  # cost / overwrite Approval


async def test_a_tool_the_specialist_may_not_use_is_refused() -> None:
    out = await research_registry().call(VERIFICATION, "search_company_documents",
                                         {"query": "x"}, _env())
    assert "not available to the verification agent" in str(out.error)
    out = await agent_registry().call(RESEARCH, "run_extraction", {}, _env())
    assert "not available to the research agent" in str(out.error)
    out = await agent_registry().call(REPORTING, "search_company_documents",
                                      {"query": "revenue"}, _env())
    assert "not available to the reporting agent" in str(out.error)


async def test_invalid_arguments_are_a_structured_error() -> None:
    out = await research_registry().call(RESEARCH, "get_financial_fact",
                                         {"concept": "RFOGRS", "fiscal_year": "2026",
                                          "extra": 1}, _env())
    assert out.arguments is None
    assert "invalid arguments" in str(out.error) and "fiscal_year" in str(out.error)
    assert "extra" in str(out.error)
    out = await agent_registry().call(COMPARISON, "compare", {
        "mode": "historical", "concept": "RFOGRS", "metric": "pat_margin",
        "subjects": [{"fiscal_year": "FY2024-25"}, {"fiscal_year": "FY2025-26"}]}, _env())
    assert "exactly one of concept or metric" in str(out.error)


async def test_a_read_only_registry_offers_and_admits_no_write_tool() -> None:
    reg = research_registry()
    reg.register(_tool("delete_report", WriteClass.CONSEQUENTIAL_WRITE))
    reg.register(_tool("save_note", WriteClass.CONTROLLED_WRITE))
    for name in ("delete_report", "save_note"):
        out = await reg.call(RESEARCH, name, {}, _env())
        assert "agents may only read" in str(out.error)
    assert "delete_report" not in {
        s["function"]["name"] for s in reg.schemas_for(RESEARCH)}  # type: ignore[index]


async def test_a_write_that_needs_an_approval_is_never_made_without_one() -> None:
    made: list[str] = []

    async def write(args: BaseModel, env: ToolEnv) -> ToolResult:
        made.append("x")
        return ToolResult({"ok": True})

    async def costly(args: BaseModel, env: ToolEnv) -> Gate | None:
        return Gate(action="spend", write_class=WriteClass.CONTROLLED_WRITE, summary={"n": 99})

    reg = research_registry()
    reg.allow_writes = True
    reg.register(_tool("drop", WriteClass.CONSEQUENTIAL_WRITE, write))
    reg.register(_tool("spend", WriteClass.CONTROLLED_WRITE, write, gate=costly))
    reg.register(_tool("note", WriteClass.CONTROLLED_WRITE, write))
    env = _env()
    assert (await reg.gate(RESEARCH, "drop", {}, env)) is not None
    assert (await reg.gate(RESEARCH, "spend", {}, env)) == Gate(
        "spend", WriteClass.CONTROLLED_WRITE, {"n": 99})
    assert (await reg.gate(RESEARCH, "note", {}, env)) is None
    for name in ("drop", "spend"):
        out = await reg.call(RESEARCH, name, {}, env)
        assert "needs the Invitee's Approval" in str(out.error)
    assert made == []
    assert (await reg.call(RESEARCH, "spend", {}, env, approved=True)).error is None
    assert (await reg.call(RESEARCH, "note", {}, env)).error is None
    assert made == ["x", "x"]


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


@pytest.mark.parametrize(("specialist", "schema_name"), [
    (RESEARCH, "get_financial_fact"), (ANALYTICS, "calculate_metric"),
    (EXTRACTION, "run_extraction"), (COMPARISON, "compare"),
    (REPORTING, "save_research_report")])
def test_schemas_are_closed_objects(specialist: str, schema_name: str) -> None:
    schema = next(s for s in agent_registry().schemas_for(specialist)
                  if s["function"]["name"] == schema_name)  # type: ignore[index]
    params = schema["function"]["parameters"]  # type: ignore[index]
    assert isinstance(params, Mapping) and params["additionalProperties"] is False


# --- get_note_references: the Evidence ids a model actually passes (F-TL-3) --

_DOC = "a411b2fd-05e1-4a12-b2da-134009dd4a9d"


async def test_note_references_of_a_table_id_follow_its_lines(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Live eval 2026-12-13: 20 of 32 calls passed a TABLE (or fact) id and
    failed with a raw StructuralTarget ValidationError. A table, a cell and a
    fact id now resolve to the notes their lines cite."""
    from fdi.modules.retrieval.services.unified import RetrievalService

    asked: list[str] = []

    async def note_references(self: RetrievalService, evidence_id: str) -> list[object]:
        asked.append(evidence_id)
        return []

    monkeypatch.setattr(RetrievalService, "note_references", note_references, raising=False)
    ids = (f"{_DOC}:t96", f"{_DOC}:t96:r3:c1", f"{_DOC}:fact:standalone:RFOGRS",
           f"{_DOC}:li:st:standalone:profit_and_loss:r4")
    for evidence_id in ids:
        out = await research_registry().call(
            RESEARCH, "get_note_references",
            {"evidence_id": evidence_id, "doc_id": None, "note_ref": None}, _env())
        assert out.error is None, out.error
        assert out.result["evidence"] == []
    assert asked == list(ids)


@pytest.mark.parametrize("evidence_id", [
    f"{_DOC}:s12", f"{_DOC}:p40", f"{_DOC}:note:standalone:2.17", "not-an-id"])
async def test_note_references_refuses_other_ids_with_a_usable_error(evidence_id: str) -> None:
    out = await research_registry().call(
        RESEARCH, "get_note_references", {"evidence_id": evidence_id}, _env())
    assert out.error is not None
    assert "ValidationError" not in out.error
    assert "line_item" in out.error and "table" in out.error and "fact" in out.error
    assert "note_ref" in out.error


async def test_note_references_of_a_big_table_stay_bounded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json

    from fdi.modules.agents.domain.responses import TOOL_RESULT_MAX_CHARS
    from fdi.modules.facts.domain.evidence import Evidence, EvidenceKind, ReportMeta
    from fdi.modules.retrieval.services.unified import RetrievalService

    report = ReportMeta(doc_id=_DOC, doc_key="rites-2024-25", version=1)
    notes = [Evidence(evidence_id=f"{_DOC}:note:standalone:{n}", kind=EvidenceKind.NOTE,
                      report=report, content="x" * 5_000,
                      links=tuple(f"{_DOC}:li:st:standalone:profit_and_loss:r{r}"
                                  for r in range(3)))
             for n in range(30)]

    async def note_references(self: RetrievalService, evidence_id: str) -> list[Evidence]:
        return notes

    monkeypatch.setattr(RetrievalService, "note_references", note_references, raising=False)
    out = await research_registry().call(
        RESEARCH, "get_note_references", {"evidence_id": f"{_DOC}:t96"}, _env())
    assert out.error is None
    assert len(out.result["evidence"]) == 12  # type: ignore[arg-type]
    assert out.result["omitted_notes"] == 18
    assert len(json.dumps(out.result)) < TOOL_RESULT_MAX_CHARS
