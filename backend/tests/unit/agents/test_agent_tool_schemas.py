def test_tool_schemas_has_seven_entries_all_dispatched() -> None:
    from fdi.modules.agents.tools.retrieval import _DISPATCH, TOOL_SCHEMAS

    assert len(TOOL_SCHEMAS) == 7
    names = {s["function"]["name"] for s in TOOL_SCHEMAS}
    assert names == set(_DISPATCH.keys())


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
