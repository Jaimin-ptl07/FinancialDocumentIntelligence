"""Facts' HTTP views (S5): the request and response bodies of
`/api/v1/companies/{id}/financial-*` and `/api/v1/analytics/*`, and the
patterns and limits they validate with. Values are exact decimals serialised as
strings."""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

_FY = r"^FY\d{4}(-\d{2})?$"
_TAG = r"^[A-Za-z0-9_]{1,64}$"
_ID = r"^[A-Za-z0-9-]{1,64}$"
_MAX_CONCEPTS = 50
_MAX_YEARS = 20
_MAX_COMPANIES = 20


class BasisIn(StrEnum):
    CONSOLIDATED = "consolidated"
    STANDALONE = "standalone"
    UNKNOWN = "unknown"


FiscalYear = Annotated[str, Field(pattern=_FY)]
ConceptTag = Annotated[str, Field(pattern=_TAG)]


class UnitOut(BaseModel):
    label: str
    currency: str | None
    scale: str
    printed: str
    # Where it was read: "table", "line_kind", or -- inherited from the note
    # (#68) -- "note_heading" / "notes_declaration"; "" when unknown.
    source: str


class ObservationOut(BaseModel):
    id: str
    doc_id: str
    doc_key: str | None
    version: int | None
    report_fiscal_year: str
    column: str
    source: str
    value: str | None
    printed: str | None
    unit: UnitOut
    normalised: str | None
    period_kind: str
    period_end: str | None
    label: str
    page: int | None
    table_index: int | None
    evidence_id: str | None
    line_item_evidence_id: str | None
    validation: str
    confidence: str | None
    inputs: list[str]


class CheckOut(BaseModel):
    rule_id: str
    kind: str
    severity: str
    passed: bool
    tags: list[str]
    expected: str
    actual: str | None
    delta: str | None


class DifferenceOut(BaseModel):
    original: ObservationOut
    difference: str | None


class FactOut(BaseModel):
    concept: str
    fiscal_year: str
    basis: str
    status: str
    value: str | None
    printed: str | None
    unit: UnitOut
    normalised: str | None
    period_kind: str
    period_end: str | None
    validation: str
    restated: bool
    restatement: DifferenceOut | None
    sources_differ: DifferenceOut | None
    derived: ObservationOut | None
    evidence_ids: list[str]
    selected: ObservationOut
    observations: list[ObservationOut]
    checks: list[CheckOut]


class GapOut(BaseModel):
    concept: str
    fiscal_year: str
    basis: str
    reason: str


class FactsOut(BaseModel):
    company_id: str
    basis: str
    facts: list[FactOut]
    gaps: list[GapOut]


class HistoryCellOut(BaseModel):
    fiscal_year: str
    fact: FactOut | None
    gap: str | None


class HistoryRowOut(BaseModel):
    concept: str
    cells: list[HistoryCellOut]


class HistoryOut(BaseModel):
    company_id: str
    basis: str
    fiscal_years: list[str]
    rows: list[HistoryRowOut]


# -- analytics ----------------------------------------------------------------


class MetricOut(BaseModel):
    name: str
    label: str
    formula: str
    unit: str
    inputs: list[dict[str, object]]
    description: str


class MetricInputOut(BaseModel):
    name: str
    concept: str
    fiscal_year: str
    value: str | None
    unit: str
    normalised: str | None
    status: str
    evidence_ids: list[str]


class MetricResultOut(BaseModel):
    metric: str
    company_id: str
    fiscal_year: str
    basis: str
    status: str
    value: str | None
    unit: str
    formula: str
    inputs: list[MetricInputOut]
    reasons: list[str]
    warnings: list[str]
    normalised: str | None
    period_end: str | None


class VerdictOut(BaseModel):
    comparable: bool
    reasons: list[str]
    warnings: list[str]


class CalculateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    metric: str = Field(pattern=_TAG)
    company_id: str = Field(pattern=_ID)
    fiscal_years: list[FiscalYear] = Field(min_length=1, max_length=_MAX_YEARS)
    basis: BasisIn = BasisIn.CONSOLIDATED


class CompareCompaniesIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    metric: str = Field(pattern=_TAG)
    company_ids: list[Annotated[str, Field(pattern=_ID)]] = Field(
        min_length=2, max_length=_MAX_COMPANIES)
    fiscal_year: FiscalYear
    basis: BasisIn = BasisIn.CONSOLIDATED


class CalculationOut(BaseModel):
    results: list[MetricResultOut]


class ComparisonOut(BaseModel):
    results: list[MetricResultOut]
    comparisons: list[VerdictOut]
