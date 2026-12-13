"""Derived figures reach the answer (F-AN-6, live eval 2026-12-13).

Asked for a margin, a ratio, a residual or a total, the /ask Research agent
fetched and verified the inputs and answered with them: it could not compute
(`calculate_metric` was the Analytics agent's alone, and a lookup runs one
Research task) and was told never to. Now the Research agent computes through
FDI's tools, the computed figure is a Claim citing its inputs, and
verification recomputes it from the Financial facts -- so it is verified, and
a missing input is reported as a gap rather than left unsaid."""

from datetime import date
from decimal import Decimal
from typing import Any

from fdi.modules.agents.domain.claims import (
    Check,
    Claim,
    ClaimKind,
    ClaimStatus,
    EvidenceView,
    verify_figure,
)
from fdi.modules.agents.domain.formula import Formula, Term, render
from fdi.modules.agents.prompts import RESEARCH as RESEARCH_PROMPT
from fdi.modules.agents.tools.registry import (
    ANALYTICS,
    RESEARCH,
    VERIFICATION,
    ReportedGap,
    ToolEnv,
    reported_gaps,
    research_registry,
)
from fdi.modules.facts.domain.financial_facts import (
    Column,
    FactStatus,
    FinancialFact,
    GapReason,
    Observation,
    PeriodKind,
    Source,
)
from fdi.modules.facts.service import Gap
from fdi.modules.research.supervisor.verification import metric_view
from fdi.shared.reporting_unit import ReportingUnit

CRORE = ReportingUnit("INR", Decimal("10000000"), "INR crore")
TCS, FY = "c-tcs", "FY2025-26"


def _fact(concept: str, value: str, *, company: str = TCS) -> FinancialFact:
    o = Observation(
        doc_id="d-tcs", doc_key="tcs-2025-26", version=1, report_fiscal_year=FY,
        company_id=company, basis="consolidated", concept=concept, fiscal_year=FY,
        column=Column.CURRENT, source=Source.GRAPH_FACE, value=Decimal(value), printed=value,
        unit=CRORE, period_kind=PeriodKind.DURATION, period_end=date(2026, 3, 31))
    return FinancialFact(company, concept, FY, "consolidated", FactStatus.REPORTED,
                         selected=o, observations=(o,))


class _Facts:
    """FinancialFactService's read surface, over a fixed set of facts."""

    def __init__(self, *facts: FinancialFact) -> None:
        self._facts = {f.key: f for f in facts}

    async def concepts(self) -> dict[str, object]:
        return {}

    async def fact(self, *, company_id: str, concept: str, fiscal_year: str, basis: str
                   ) -> tuple[FinancialFact | None, Gap | None, tuple[()]]:
        found = self._facts.get((company_id, concept, fiscal_year, basis))
        if found is None:
            return None, Gap(concept, fiscal_year, basis, GapReason.MISSED), ()
        return found, None, ()


class _Env(ToolEnv):
    def facts(self) -> Any:  # type: ignore[override]
        return self.__dict__["_fake"]


def _env(*facts: FinancialFact) -> ToolEnv:
    env = _Env(session=object(), store=object(), company_id=TCS)  # type: ignore[arg-type]
    object.__setattr__(env, "_fake", _Facts(*facts))
    return env


TCS_FACTS = (_fact("PATR", "49454"), _fact("TOTRNOTINR", "271423"),
             _fact("TOTEXP", "205936"))


# --------------------------------------------------------------- tools


def test_the_research_agent_can_compute_what_it_is_asked_for() -> None:
    """A lookup runs one Research task: if it cannot compute, a margin is
    answered with its inputs. Analytics and Verification keep the tools."""
    names = {t.name for t in research_registry().for_specialist(RESEARCH)}
    assert {"calculate_metric", "calculate_formula"} <= names
    for specialist in (ANALYTICS, VERIFICATION):
        assert "calculate_formula" in {
            t.name for t in research_registry().for_specialist(specialist)}


def test_calculate_metric_names_the_catalogue_to_the_model() -> None:
    description = research_registry().tools["calculate_metric"].description
    for name in ("net_profit_margin", "effective_tax_rate", "current_ratio"):
        assert name in description


async def test_calculate_formula_computes_a_residual_and_cites_its_inputs() -> None:
    out = await research_registry().call(RESEARCH, "calculate_formula", {
        "numerator": [{"concept": "TOTRNOTINR", "fiscal_year": FY},
                      {"concept": "TOTEXP", "fiscal_year": FY, "sign": "-"}]},
        _env(*TCS_FACTS))
    assert out.error is None
    r = out.result
    assert (r["status"], r["value"], r["unit"]) == ("ok", "65487", "INR crore")
    assert r["metric"] == render(Formula(numerator=(
        Term("TOTRNOTINR", TCS, FY, "consolidated"),
        Term("TOTEXP", TCS, FY, "consolidated", -1))))
    assert len(out.evidence_ids) == 2
    assert r["evidence_ids"] == list(out.evidence_ids)
    assert [i["concept"] for i in r["inputs"]] == ["TOTRNOTINR", "TOTEXP"]  # type: ignore[index, union-attr]


async def test_calculate_formula_computes_a_percent() -> None:
    out = await research_registry().call(RESEARCH, "calculate_formula", {
        "numerator": [{"concept": "PATR", "fiscal_year": FY}],
        "denominator": [{"concept": "TOTRNOTINR", "fiscal_year": FY}], "percent": True},
        _env(*TCS_FACTS))
    assert (out.result["value"], out.result["unit"]) == ("18.2203", "percent")


async def test_a_missing_input_is_a_reported_gap_not_a_silence() -> None:
    args = {"numerator": [{"concept": "PBTR", "fiscal_year": FY},
                          {"concept": "PATR", "fiscal_year": FY, "sign": "-"}],
            "denominator": [{"concept": "PBTR", "fiscal_year": FY}], "percent": True}
    out = await research_registry().call(RESEARCH, "calculate_formula", args,
                                         _env(*TCS_FACTS))
    assert out.result["status"] == "not_computable" and out.result["value"] is None
    assert reported_gaps("calculate_formula", out.arguments or {}, out.result) == [
        ReportedGap(company_id=TCS, concept="PBTR", fiscal_year=FY, basis="consolidated",
                    reason="missed")]


def test_a_metric_s_missing_inputs_are_reported_gaps() -> None:
    result = {"results": [{"metric": "effective_tax_rate", "status": "not_computable",
                           "value": None}],
              "gaps": [{"company_id": TCS, "concept": "PBTR", "fiscal_year": FY,
                        "basis": "consolidated", "reason": "missed"}]}
    assert reported_gaps("calculate_metric", {"metric": "effective_tax_rate"}, result) == [
        ReportedGap(company_id=TCS, concept="PBTR", fiscal_year=FY, basis="consolidated",
                    reason="missed")]


async def test_calculate_metric_reports_which_input_it_is_missing() -> None:
    class _Calc(_Facts):
        async def calculate(self, **kw: object) -> list[object]:
            from fdi.modules.facts.domain.calculation import CATALOGUE, calculate_one
            facts = {(f.concept, f.fiscal_year): f for f in self._facts.values()}
            return [calculate_one(CATALOGUE[str(kw["metric"])], company_id=TCS,
                                  fiscal_year=FY, basis="consolidated", facts=facts)]

    env = _env()
    object.__setattr__(env, "_fake", _Calc(*TCS_FACTS))
    out = await research_registry().call(RESEARCH, "calculate_metric", {
        "metric": "effective_tax_rate", "fiscal_years": [FY]}, env)
    assert out.result["gaps"] == [{"company_id": TCS, "concept": "PBTR", "fiscal_year": FY,
                                   "basis": "consolidated", "reason": "missed"}]


# --------------------------------------------------------------- verification


def _derived(metric: str, value: str, unit: str) -> Claim:
    return Claim(claim_id="c1", text=f"TCS's figure was {value}", kind=ClaimKind.FIGURE,
                 evidence_ids=("d-tcs:fact:consolidated:PATR",), company_id=TCS,
                 metric=metric, fiscal_year=FY, basis="consolidated", value=value, unit=unit)


async def test_verification_recomputes_a_formula_from_the_facts() -> None:
    formula = render(Formula(numerator=(Term("PATR", TCS, FY, "consolidated"),),
                             denominator=(Term("TOTRNOTINR", TCS, FY, "consolidated"),),
                             percent=True))
    view = await metric_view(_Facts(*TCS_FACTS), _derived(formula, "18.22", "percent"))  # type: ignore[arg-type]
    assert view is not None and (view.value, view.unit) == (Decimal("18.2203"), "percent")
    missing = await metric_view(_Facts(TCS_FACTS[0]), _derived(formula, "18.22", "percent"))  # type: ignore[arg-type]
    assert missing is not None and missing.value is None
    garbled = await metric_view(_Facts(*TCS_FACTS), _derived("formula:PATR", "1", ""))  # type: ignore[arg-type]
    assert garbled is not None and garbled.value is None


async def test_a_computed_figure_citing_its_inputs_is_verified() -> None:
    formula = render(Formula(numerator=(Term("TOTRNOTINR", TCS, FY, "consolidated"),
                                        Term("TOTEXP", TCS, FY, "consolidated", -1))))
    claim = _derived(formula, "65,487", "crore")
    view = await metric_view(_Facts(*TCS_FACTS), claim)  # type: ignore[arg-type]
    cited = [EvidenceView(evidence_id="d-tcs:fact:consolidated:PATR", exists=True,
                          kind="fact", company_id=TCS, report_fiscal_year=FY,
                          fiscal_years=(FY,), basis="consolidated", unit=CRORE,
                          content="Profit for the year: 49,454", value=Decimal("49454"))]
    out = verify_figure(claim, cited, metric=view)
    assert out.status is ClaimStatus.VERIFIED, out.reason
    assert next(c for c in out.checks if c.check is Check.RECONCILIATION).passed is True
    wrong = verify_figure(_derived(formula, "65,000", "crore"), cited, metric=view)
    assert wrong.status is ClaimStatus.CONTRADICTED


# --------------------------------------------------------------- prompt


def test_the_research_prompt_sends_derived_figures_to_the_calculators() -> None:
    text = RESEARCH_PROMPT.text
    assert RESEARCH_PROMPT.version >= 3
    assert "calculate_metric" in text and "calculate_formula" in text
    assert "Metrics are the Analytics agent's" not in text
