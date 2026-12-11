"""An agent finds a Concept's tag instead of guessing one (L7 live run,
2026-12-07: the Research agent asked get_financial_fact for invented tags
such as `RFOGRS_total_income`, got a bare `not_found` gap indistinguishable
from an undisclosed line, and answered "could not verify" although the fact
existed)."""

from __future__ import annotations

import pytest

from fdi.modules.agents.tools.registry import RESEARCH, ToolEnv
from fdi.modules.research.tools.specialists import agent_registry
from tests.integration.agents.runtime.supervisor_support import Acme, seed_acme

pytestmark = pytest.mark.integration

REGISTRY = agent_registry()


@pytest.fixture
async def acme(session_factory, store) -> Acme:
    return await seed_acme(session_factory, store)


async def _call(session_factory, store, acme: Acme, tool: str,  # type: ignore[no-untyped-def]
                args: dict[str, object], specialist: str = RESEARCH) -> dict[str, object]:
    async with session_factory() as s:
        env = ToolEnv(session=s, store=store, company_id=acme.company_id)
        outcome = await REGISTRY.call(specialist, tool, args, env)
        await s.rollback()
    return outcome.result


async def test_find_concepts_names_the_tag_for_an_analyst_s_words(
    session_factory, store, acme
) -> None:
    result = await _call(session_factory, store, acme, "find_concepts",
                         {"query": "gross revenue from operations"})
    concepts = result["concepts"]
    assert isinstance(concepts, list) and concepts
    assert concepts[0] == {"concept": "RFOGRS", "name": "Gross Revenue from Operations",
                           "statement": "Profit and Loss"}


async def test_an_unknown_tag_is_an_error_with_suggestions_not_a_gap(
    session_factory, store, acme
) -> None:
    result = await _call(session_factory, store, acme, "get_financial_fact",
                         {"concept": "RFOGRS_gross_revenue", "fiscal_year": "FY2025-26"})
    assert "fact" not in result
    assert "unknown concept" in str(result["error"])
    assert "find_concepts" in str(result["error"])
    assert "RFOGRS" in [s["concept"] for s in result["did_you_mean"]]  # type: ignore[union-attr]


async def test_a_known_tag_still_answers(session_factory, store, acme) -> None:
    result = await _call(session_factory, store, acme, "get_financial_fact",
                         {"concept": "RFOGRS", "fiscal_year": "FY2025-26"})
    assert result["fact"] is not None


async def test_every_concept_taking_tool_refuses_an_unknown_tag(
    session_factory, store, acme
) -> None:
    history = await _call(session_factory, store, acme, "compare_concept_across_reports",
                          {"concept": "TOTAL_REVENUE"})
    assert "unknown concept" in str(history["error"])
    compared = await _call(session_factory, store, acme, "compare", {
        "mode": "historical", "concept": "TOTAL_REVENUE",
        "subjects": [{"fiscal_year": "FY2025-26"}, {"fiscal_year": "FY2024-25"}]},
        specialist="comparison")
    assert "unknown concept" in str(compared["error"])


async def test_an_unknown_metric_is_an_error_naming_the_metrics_meant(
    session_factory, store, acme
) -> None:
    # The L7 run guessed `NETMARGIN`; the bare `unknown metric` error left the
    # agent guessing again (and Verification cannot call list_metrics).
    result = await _call(session_factory, store, acme, "calculate_metric",
                         {"metric": "NETMARGIN", "fiscal_years": ["FY2025-26"]},
                         specialist="verification")
    assert "results" not in result
    assert "unknown metric" in str(result["error"])
    suggested = [m["metric"] for m in result["did_you_mean"]]  # type: ignore[union-attr]
    assert suggested[0] == "net_profit_margin"
    assert "return_on_equity" in result["available"]  # type: ignore[operator]


async def test_a_known_metric_still_computes(session_factory, store, acme) -> None:
    result = await _call(session_factory, store, acme, "calculate_metric",
                         {"metric": "net_profit_margin", "fiscal_years": ["FY2025-26"]},
                         specialist="analytics")
    assert "error" not in result
    assert result["results"]


async def test_compare_refuses_an_unknown_metric_with_suggestions(
    session_factory, store, acme
) -> None:
    compared = await _call(session_factory, store, acme, "compare", {
        "mode": "historical", "metric": "ROE",
        "subjects": [{"fiscal_year": "FY2025-26"}, {"fiscal_year": "FY2024-25"}]},
        specialist="comparison")
    assert "unknown metric" in str(compared["error"])
    assert compared["did_you_mean"][0]["metric"] == "return_on_equity"  # type: ignore[index]
