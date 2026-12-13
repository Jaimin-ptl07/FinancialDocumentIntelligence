"""The gaps research ran into, carried from the run's fact-tool calls to the
answer (#140). Pure: recorded tool calls and a scope in, named gaps out."""

from fdi.modules.agents import ReportedGap
from fdi.modules.agents.domain.answer_policy import AnswerGap, Holding
from fdi.modules.agents.models import AgentToolInvocationRow
from fdi.modules.research.supervisor.gaps import answer_gaps, run_gaps
from fdi.modules.research.supervisor.state import SupervisorState

SCOPE: SupervisorState = {"scope": {
    "company_id": "ril", "company_ids": ["ril"],
    "companies": [{"company_id": "ril", "name": "Reliance Industries Limited"}],
    "reports": [
        {"doc_id": "d26", "fiscal_year": "FY2025-26", "bases": ["consolidated"],
         "company_id": "ril"},
        {"doc_id": "d25", "fiscal_year": "FY2024-25", "bases": ["standalone", "consolidated"],
         "company_id": "ril"},
    ]}}


def _row(step: int, tool: str, arguments: dict[str, object], result: dict[str, object],
         status: str = "completed") -> AgentToolInvocationRow:
    return AgentToolInvocationRow(
        id=f"r{step}", run_id="run", task_id="t", step=step, ordinal=0,
        tool_call_id=f"c{step}", tool=tool, write_class="read_only", arguments=arguments,
        status=status, result=result, error=None, evidence_count=0, duration_ms=1)


def _fact_gap(step: int, concept: str, fy: str, basis: str, reason: str,
              company_id: str | None = None) -> AgentToolInvocationRow:
    return _row(step, "get_financial_fact",
                {"concept": concept, "fiscal_year": fy, "basis": basis,
                 "company_id": company_id},
                {"fact": None, "gap": {"concept": concept, "fiscal_year": fy, "basis": basis,
                                       "reason": reason}})


def test_gaps_are_read_from_completed_fact_calls_once_each_with_the_scope_company() -> None:
    rows = [
        _fact_gap(2, "RFOGRS", "FY2023-24", "standalone", "no_report"),
        _fact_gap(1, "PATR", "FY2023-24", "standalone", "no_report"),
        _fact_gap(3, "RFOGRS", "FY2023-24", "standalone", "no_report"),  # asked again
        _row(4, "get_financial_fact", {"concept": "X"}, {"error": "unknown concept"},
             status="failed"),
        _row(5, "search_company_documents", {"query": "revenue"}, {"evidence": []}),
    ]
    assert run_gaps(rows, SCOPE) == [
        ReportedGap("ril", "PATR", "FY2023-24", "standalone", "no_report"),
        ReportedGap("ril", "RFOGRS", "FY2023-24", "standalone", "no_report"),
    ]


def test_gaps_are_named_and_paired_with_what_fdi_holds_for_the_company() -> None:
    gaps, holdings = answer_gaps(
        [ReportedGap("ril", "RFOGRS", "FY2023-24", "standalone", "no_report"),
         ReportedGap("other", "RFOGRS", "FY2023-24", "standalone", "no_report")],
        SCOPE, {"RFOGRS": "Revenue from operations"})
    assert gaps == [AnswerGap("Reliance Industries Limited", "Revenue from operations",
                              "FY2023-24", "standalone", "no_report")]
    assert holdings == [Holding("Reliance Industries Limited", (
        ("FY2024-25", ("consolidated", "standalone")), ("FY2025-26", ("consolidated",))))]


def test_no_gap_means_nothing_to_state() -> None:
    assert answer_gaps([], SCOPE, {}) == ([], [])


def test_the_scope_names_the_years_and_basis_fdi_holds_no_report_for() -> None:
    from fdi.modules.agents.domain.answer_policy import Missing
    from fdi.modules.research.supervisor.gaps import scope_gaps

    state: SupervisorState = {"scope": {
        **SCOPE["scope"], "fiscal_years": ["FY2027-28", "FY2025-26", "FY2024-25"],
        "basis": "standalone"}}
    missing, holdings = scope_gaps(state)
    assert missing == [
        Missing("Reliance Industries Limited", "FY2027-28"),
        # FY2025-26's Report covers only consolidated statements.
        Missing("Reliance Industries Limited", "FY2025-26", "standalone"),
    ]
    assert holdings == [Holding("Reliance Industries Limited", (
        ("FY2024-25", ("consolidated", "standalone")), ("FY2025-26", ("consolidated",))))]


def test_a_scope_with_no_company_lacks_nothing_it_can_name() -> None:
    from fdi.modules.research.supervisor.gaps import scope_gaps

    assert scope_gaps({"scope": {"fiscal_years": ["FY2027-28"]}}) == ([], [])
    assert scope_gaps({}) == ([], [])
