"""The Analytics and Comparison agents' own tools (S8, design §4.4 / §4.5,
Workflow C, ADR-0013). Read-only: FDI computes, the agents plan and explain.

    list_metrics   S5's closed Metric catalogue (an unknown Metric is
                   `not_computable`, never improvised)          Analytics, Comparison
    compare        a Concept or Metric across Fiscal years (historical) or
                   Companies (peer), Financial facts first; S5's comparability
                   rule judges every pair                         Comparison

A subject with no Financial fact comes back as a gap naming the reason, and
the result says which Concepts need `search_company_documents` (S4's
cross-document retrieval) -- the only time a comparison reads Report text.
"""

from typing import Annotated, Final, Literal

from pydantic import BaseModel, Field, StringConstraints, model_validator

from fdi.modules.agents.domain.runtime import WriteClass
from fdi.modules.agents.tools.registry import (
    ANALYTICS,
    COMPARISON,
    Args,
    RegisteredTool,
    ToolEnv,
    ToolResult,
    dec,
    fact_evidence_id,
    unknown_concept,
    unknown_metric,
)
from fdi.modules.facts import FinancialFactsError
from fdi.modules.facts.domain.calculation import CATALOGUE, MetricResult
from fdi.modules.facts.domain.comparison import (
    Comparison,
    ComparisonError,
    Mode,
    Subject,
    SubjectValue,
    compare,
    order_subjects,
)
from fdi.modules.facts.domain.financial_facts import FinancialFact

_Id = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
_FY = Annotated[str, StringConstraints(pattern=r"^FY\d{4}(-\d{2})?$")]
_Tag = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.-]{1,64}$")]


class _NoArgs(Args):
    pass


async def _list_metrics(args: BaseModel, env: ToolEnv) -> ToolResult:
    return ToolResult({"metrics": [{
        "metric": m.name, "label": m.label, "formula": m.formula, "unit": m.unit.value,
        "inputs": [{"name": i.name, "concepts": list(i.concepts), "offset": i.offset}
                   for i in m.inputs],
        "description": m.description} for m in CATALOGUE.values()]})


class SubjectArgs(Args):
    company_id: _Id | None = Field(default=None, description="default: the run's Company")
    fiscal_year: _FY
    basis: Literal["consolidated", "standalone"] = "consolidated"


class CompareArgs(Args):
    mode: Literal["historical", "peer"]
    concept: _Tag | None = Field(
        default=None, description="an exact taxonomy tag, e.g. RFOGRS (see find_concepts)")
    metric: _Tag | None = Field(default=None, description="a Metric from list_metrics")
    subjects: list[SubjectArgs] = Field(min_length=2, max_length=10)

    @model_validator(mode="after")
    def _one_measure(self) -> "CompareArgs":
        if (self.concept is None) == (self.metric is None):
            raise ValueError("give exactly one of concept or metric")
        return self


def subject_value_body(v: SubjectValue) -> dict[str, object]:
    s = v.subject
    out: dict[str, object] = {
        "company_id": s.company_id, "fiscal_year": s.fiscal_year, "basis": s.basis,
        "value": dec(v.value), "unit": v.unit, "normalised": dec(v.normalised),
        "gap": v.gap, "evidence_ids": [],
    }
    item = v.item
    if item is None:
        return out
    if isinstance(item, FinancialFact):
        out |= {"evidence_ids": [fact_evidence_id(item)], "printed": item.selected.printed,
                "restated": item.restated, "doc_id": item.selected.doc_id,
                "page": item.selected.page}
    elif isinstance(item, MetricResult):
        out |= {"status": item.status.value, "formula": item.formula,
                "reasons": list(item.reasons),
                "evidence_ids": sorted({fact_evidence_id(i.fact) for i in item.inputs}),
                "inputs": [{"name": i.name, "concept": i.concept,
                            "fiscal_year": i.fiscal_year, "value": dec(i.fact.value),
                            "unit": i.fact.unit.label,
                            "evidence_id": fact_evidence_id(i.fact)} for i in item.inputs]}
    return out


def comparison_body(c: Comparison, measure_kind: str) -> dict[str, object]:
    needs_text = sorted({f"{v.subject.company_id} {v.subject.fiscal_year}"
                         for v in c.values if not v.available}) if measure_kind == "concept" \
        else []
    return {
        "mode": c.mode.value, "measure_kind": measure_kind, "measure": c.measure,
        "comparable": c.comparable, "reasons": list(c.reasons),
        "values": [subject_value_body(v) for v in c.values],
        "verdicts": [{"a": v.a, "b": v.b, "comparable": v.comparable,
                      "reasons": list(v.reasons), "warnings": list(v.warnings),
                      "change": dec(v.change), "change_percent": dec(v.change_percent)}
                     for v in c.verdicts],
        "needs_report_text": needs_text,
    }


async def _compare(args: BaseModel, env: ToolEnv) -> ToolResult:
    a = CompareArgs.model_validate(args)
    subjects: list[Subject] = []
    for given in a.subjects:
        company = given.company_id or env.company_id
        if company is None:
            return ToolResult({"error": "no Company: resolve_company first, or pass "
                                        "company_id for every subject"})
        subjects.append(Subject(company, given.fiscal_year, given.basis))
    if a.concept is not None and (refused := await unknown_concept(env, a.concept)) is not None:
        return refused
    if a.metric is not None and (refused := unknown_metric(a.metric)) is not None:
        return refused
    mode = Mode(a.mode)
    try:
        ordered = order_subjects(mode, subjects)
    except ComparisonError as exc:
        return ToolResult({"error": str(exc)})
    facts = env.facts()
    values: list[SubjectValue] = []
    for subject in ordered:
        if a.metric is not None:
            try:
                (metric_result, *_rest) = await facts.calculate(
                    metric=a.metric, company_id=subject.company_id,
                    fiscal_years=[subject.fiscal_year], basis=subject.basis)
            except FinancialFactsError as exc:
                return ToolResult({"error": f"{exc}; the Metric is not_computable"})
            values.append(SubjectValue(subject, metric_result, None
                                       if metric_result.value is not None
                                       else ",".join(metric_result.reasons) or "not_computable"))
        else:
            assert a.concept is not None
            fact, gap, _checks = await facts.fact(
                company_id=subject.company_id, concept=a.concept,
                fiscal_year=subject.fiscal_year, basis=subject.basis)
            values.append(SubjectValue(subject, fact, None if fact is not None else (
                gap.reason.value if gap is not None else "no_fact")))
    kind = "metric" if a.metric is not None else "concept"
    compared = compare(mode, str(a.metric or a.concept), values)
    body = comparison_body(compared, kind)
    evidence = tuple(dict.fromkeys(str(i) for v in compared.values
                                   for i in subject_value_body(v)["evidence_ids"]  # type: ignore[attr-defined]
                                   ))
    return ToolResult(body, evidence)


_METRIC_READERS: Final = frozenset({ANALYTICS, COMPARISON})


def analytics_tools() -> list[RegisteredTool]:
    read = WriteClass.READ_ONLY
    return [
        RegisteredTool("list_metrics",
                       "FDI's Metric catalogue: each Metric's name, formula, inputs (as "
                       "Concepts) and unit. Only these can be computed.",
                       _NoArgs, read, _METRIC_READERS, _list_metrics),
        RegisteredTool("compare",
                       "Compare ONE Concept or Metric across Fiscal years of one Company "
                       "(mode historical) or across Companies in one Fiscal year (mode peer). "
                       "Uses FDI's Financial facts; every pair gets a comparable / "
                       "not_comparable verdict with reasons (basis, unit, period end, "
                       "restatement). Never compare figures yourself.",
                       CompareArgs, read, frozenset({COMPARISON}), _compare),
    ]
