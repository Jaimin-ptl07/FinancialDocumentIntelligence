import pytest

# Issue #64: `/ask`'s pre-S7 tools whose needs the supervisor's tools cover.
RETIRED_TOOLS = (
    "document_structure", "get_tables", "concept_lookup", "resolve_entities",
    "entity_timeline", "compare_concept_across_versions",
)


def test_search_is_the_only_tool_the_legacy_ask_loop_offers() -> None:
    from fdi.modules.agents.runtime.toolbox import retrieval_toolbox
    from fdi.modules.agents.tools.retrieval import _DISPATCH, TOOL_SCHEMAS

    names = [s["function"]["name"] for s in TOOL_SCHEMAS]
    assert names == ["search"]
    assert set(_DISPATCH) == {"search"}
    assert retrieval_toolbox().schemas == TOOL_SCHEMAS


@pytest.mark.parametrize("name", RETIRED_TOOLS)
async def test_a_retired_tool_is_an_unknown_tool_not_a_crash(name: str) -> None:
    """A run queued before the retirement may still name one."""
    from fdi.modules.agents.runtime.toolbox import retrieval_toolbox
    from fdi.modules.agents.tools.retrieval import AgentContext, execute_tool, validated_arguments

    ctx = AgentContext(session=None, store=None, embedder=None, vector_store=None)
    assert await execute_tool(name, {"doc_id": "d1"}, ctx=ctx) == {
        "error": f"unknown tool {name!r}"}
    assert validated_arguments(name, {"doc_id": "d1"}) is None
    assert retrieval_toolbox().get(name) is None


def test_the_live_agents_offer_the_replacements_and_no_retired_tool() -> None:
    """`/ask`, Conversations and Research sessions run the supervisor, whose
    tools are views over retrieve/inspect, the facts and Company resolution."""
    from fdi.modules.research.tools.specialists import agent_registry

    names = set(agent_registry().tools)
    assert names.isdisjoint(RETIRED_TOOLS)
    assert {
        "resolve_company",                 # resolve_entities, entity_timeline
        "search_document_sections", "get_document_page",  # document_structure
        "search_financial_tables", "get_table_details",   # get_tables
        "find_concepts", "get_financial_fact",            # concept_lookup
        "compare_concept_across_reports",  # compare_concept_across_versions
        "inspect_evidence",
    } <= names


def test_every_schema_required_is_subset_of_properties() -> None:
    from fdi.modules.agents.tools.retrieval import TOOL_SCHEMAS

    for schema in TOOL_SCHEMAS:
        params = schema["function"]["parameters"]
        required = set(params.get("required", []))
        properties = set(params["properties"].keys())
        assert required <= properties, schema["function"]["name"]


def test_every_schema_has_a_non_empty_description() -> None:
    from fdi.modules.agents.tools.retrieval import TOOL_SCHEMAS

    for schema in TOOL_SCHEMAS:
        assert schema["function"]["description"].strip()


# --- gaps a fact tool reports (#140) ------------------------------------------


def test_fact_tool_gaps_are_read_from_their_results() -> None:
    from fdi.modules.agents.tools.registry import ReportedGap, reported_gaps

    fact = reported_gaps(
        "get_financial_fact",
        {"concept": "RFOGRS", "fiscal_year": "FY2023-24", "basis": "standalone",
         "company_id": None},
        {"fact": None, "gap": {"concept": "RFOGRS", "fiscal_year": "FY2023-24",
                               "basis": "standalone", "reason": "no_report"}})
    assert fact == [ReportedGap(company_id=None, concept="RFOGRS", fiscal_year="FY2023-24",
                                basis="standalone", reason="no_report")]
    history = reported_gaps(
        "compare_concept_across_reports",
        {"concept": "PATR", "basis": "consolidated", "company_id": "c-1"},
        {"facts": [], "gaps": [{"fiscal_year": "FY2022-23", "reason": "not_processed"},
                               {"fiscal_year": "FY2021-22", "reason": "missed"}]})
    assert [(g.company_id, g.concept, g.fiscal_year, g.basis, g.reason) for g in history] == [
        ("c-1", "PATR", "FY2022-23", "consolidated", "not_processed"),
        ("c-1", "PATR", "FY2021-22", "consolidated", "missed")]


def test_results_that_are_not_gaps_report_none() -> None:
    from fdi.modules.agents.tools.registry import reported_gaps

    assert reported_gaps("get_financial_fact", {"concept": "RFOGRS"},
                         {"fact": {"value": "1"}}) == []
    assert reported_gaps("get_financial_fact", {"concept": "X"},
                         {"error": "unknown concept 'X'"}) == []
    assert reported_gaps("search_company_documents", {"query": "revenue"},
                         {"gaps": [{"fiscal_year": "FY2024-25", "reason": "no_report"}]}) == []
    assert reported_gaps("get_financial_fact", {}, {"fact": None, "gap": None}) == []
