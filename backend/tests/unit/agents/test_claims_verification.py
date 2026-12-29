"""Verification checks (fdi.modules.agents.domain.claims, S7): each check, then the status a
Claim ends with. Pure: no model, no database."""

from decimal import Decimal

import pytest

from fdi.modules.agents.domain.claims import (
    Check,
    Claim,
    ClaimKind,
    ClaimStatus,
    EvidenceView,
    FactView,
    MetricView,
    QualitativeVerdict,
    claim_body,
    claim_from_body,
    column_fiscal_year,
    figures_in,
    fiscal_year_ending,
    scale_of,
    verify_figure,
    verify_qualitative,
)
from fdi.shared.reporting_unit import ReportingUnit

CRORE = ReportingUnit("INR", Decimal("10000000"), "INR crore")
LAKH = ReportingUnit("INR", Decimal("100000"), "INR lakh")


def _claim(**kw: object) -> Claim:
    base = {"claim_id": "c1", "text": "Revenue was ₹2,67,021 crore", "kind": ClaimKind.FIGURE,
                "evidence_ids": ("d1:fact:consolidated:RFOGRS",), "company_id": "co",
                "concept": "RFOGRS", "fiscal_year": "FY2025-26", "basis": "consolidated",
                "value": "2,67,021", "unit": "crore"}
    base.update(kw)
    return Claim(**base)  # type: ignore[arg-type]


def _fact_evidence(**kw: object) -> EvidenceView:
    base = {"evidence_id": "d1:fact:consolidated:RFOGRS", "exists": True, "kind": "fact",
                "company_id": "co", "report_fiscal_year": "FY2025-26",
                "fiscal_years": ("FY2025-26",),
                "basis": "consolidated", "unit": CRORE,
                "content": "Revenue from operations: 2,67,021 INR crore",
                "value": Decimal("267021")}
    base.update(kw)
    return EvidenceView(**base)  # type: ignore[arg-type]


def _check(claim: Claim, name: Check) -> bool | None:
    return next(c.passed for c in claim.checks if c.check is name)


def test_a_figure_matching_its_fact_and_evidence_is_verified() -> None:
    out = verify_figure(_claim(), [_fact_evidence()],
                        fact=FactView(Decimal("267021"), CRORE, "2,67,021"))
    assert out.status is ClaimStatus.VERIFIED
    assert {c.check for c in out.checks} == set(Check) - {Check.QUALITATIVE_SUPPORT,
                                                          Check.EVIDENCE_TRUSTED}
    assert all(c.passed in (True, None) for c in out.checks)
    assert _check(out, Check.VALUE) is True


def test_right_value_wrong_basis_fails_basis() -> None:
    out = verify_figure(_claim(basis="standalone"), [_fact_evidence()])
    assert _check(out, Check.BASIS) is False
    assert out.status is ClaimStatus.UNSUPPORTED
    assert out.reason.startswith("basis")


def test_right_value_from_the_comparative_column_fails_the_fiscal_year() -> None:
    # The FY2025-26 Report's prior-year column states FY2024-25's revenue.
    cell = _fact_evidence(evidence_id="d1:t3:r1:c3", kind="table_cell",
                          fiscal_years=("FY2024-25",), value=Decimal("255324"))
    out = verify_figure(_claim(value="2,55,324"), [cell])
    assert _check(out, Check.FISCAL_YEAR) is False
    assert out.status is ClaimStatus.UNSUPPORTED


def test_crore_is_not_lakh() -> None:
    lakh = _fact_evidence(unit=LAKH, content="Revenue 2,67,021 (₹ in lakh)")
    out = verify_figure(_claim(), [lakh])
    assert _check(out, Check.UNIT) is False
    assert out.status is ClaimStatus.UNSUPPORTED


def test_a_figure_absent_from_its_evidence_is_unsupported() -> None:
    passage = _fact_evidence(evidence_id="d1:s4", kind="passage", value=None, unit=None,
                             content="Revenue grew on the back of strong demand.",
                             fiscal_years=("FY2025-26", "FY2024-25"))
    out = verify_figure(_claim(concept=None), [passage])
    assert _check(out, Check.VALUE) is False
    assert out.status is ClaimStatus.UNSUPPORTED


def test_evidence_stating_another_value_contradicts() -> None:
    out = verify_figure(_claim(value="2,70,000"), [_fact_evidence()],
                        fact=FactView(Decimal("267021"), CRORE, "2,67,021"))
    assert _check(out, Check.VALUE) is False
    assert out.status is ClaimStatus.CONTRADICTED


def test_a_recomputed_metric_that_differs_fails_reconciliation() -> None:
    margin = _claim(text="Net profit margin was 19.80%", concept=None,
                    metric="net_profit_margin", value="19.80", unit="percent")
    wrong = verify_figure(margin, [_fact_evidence()],
                          metric=MetricView(Decimal("18.2203"), "percent"))
    assert _check(wrong, Check.RECONCILIATION) is False
    assert wrong.status is ClaimStatus.CONTRADICTED
    right = verify_figure(margin.__class__(**{**margin.__dict__, "value": "18.22"}),
                          [_fact_evidence()], metric=MetricView(Decimal("18.2203"), "percent"))
    assert right.status is ClaimStatus.VERIFIED


def test_missing_evidence_is_unsupported_and_says_which() -> None:
    out = verify_figure(_claim(), [EvidenceView("d1:fact:consolidated:RFOGRS", exists=False)])
    assert out.status is ClaimStatus.UNSUPPORTED
    assert "not found" in out.reason
    assert verify_figure(_claim(evidence_ids=()), []).status is ClaimStatus.UNSUPPORTED


def test_another_companys_evidence_is_unsupported() -> None:
    out = verify_figure(_claim(), [_fact_evidence(company_id="other")])
    assert _check(out, Check.COMPANY) is False


def test_a_value_found_in_text_in_another_unit_is_compared_in_the_claims_unit() -> None:
    # 2,67,021 crore == 2,67,02,100 lakh
    text = _fact_evidence(evidence_id="d1:s2", kind="passage", value=None, unit=LAKH,
                          content="Revenue stood at 2,67,02,100 (₹ lakh).")
    out = verify_figure(_claim(concept=None, evidence_ids=("d1:s2",)), [text])
    assert _check(out, Check.VALUE) is True
    assert _check(out, Check.UNIT) is False  # the scale still differs as stated


def test_unknowns_make_a_claim_inconclusive_not_verified() -> None:
    vague = _fact_evidence(evidence_id="d1:s9", kind="passage", value=None, unit=None,
                           fiscal_years=(), basis=None, content="no numbers here")
    out = verify_figure(_claim(concept=None, value=None), [vague])
    assert out.status is not ClaimStatus.VERIFIED


def test_qualitative_claims_record_the_model_verdict_as_such() -> None:
    c = _claim(kind=ClaimKind.QUALITATIVE, text="Margins fell on employee costs",
               evidence_ids=("d1:s4",), value=None)
    passage = _fact_evidence(evidence_id="d1:s4", kind="passage", value=None)
    ok = verify_qualitative(c, [passage], QualitativeVerdict.SUPPORTED, "says so")
    assert ok.status is ClaimStatus.VERIFIED
    support = next(x for x in ok.checks if x.check is Check.QUALITATIVE_SUPPORT)
    assert support.passed is True and support.detail.startswith("model judgement")
    assert verify_qualitative(c, [passage], QualitativeVerdict.CONTRADICTED).status \
        is ClaimStatus.CONTRADICTED
    assert verify_qualitative(c, [passage], None).status is ClaimStatus.INCONCLUSIVE
    gone = verify_qualitative(c, [EvidenceView("d1:s4", exists=False)],
                              QualitativeVerdict.SUPPORTED)
    assert gone.status is ClaimStatus.UNSUPPORTED  # no Evidence, whatever the model says


def test_a_claim_round_trips_and_a_models_proposal_is_read_leniently() -> None:
    checked = verify_figure(_claim(), [_fact_evidence()])
    again = claim_from_body(claim_body(checked))
    assert again == checked
    proposed = claim_from_body({"text": "PAT 49,454", "kind": "figure", "value": 49454,
                                "evidence_ids": ["d1:fact:consolidated:PATR", 7]})
    assert proposed is not None and proposed.value == "49454"
    assert proposed.evidence_ids == ("d1:fact:consolidated:PATR",)
    assert claim_from_body({"text": "x", "kind": "opinion"}) is None
    assert claim_from_body({"text": " ", "kind": "figure"}) is None


@pytest.mark.parametrize(("text", "expected"), [
    ("Revenue was 2,67,021 crore in FY2025-26", [Decimal("267021")]),
    ("Margin 18.22% vs 17.9% in 2024-25", [Decimal("18.22"), Decimal("17.9")]),
    ("In 2025 the loss was (1,234)", [Decimal("-1234")]),
    ("No figures.", []),
])
def test_figures_in_text_skip_years_and_fiscal_labels(text, expected) -> None:
    assert figures_in(text) == expected


def test_units_and_years() -> None:
    assert scale_of("₹ crore") == scale_of("crore") == Decimal("10000000")
    assert scale_of("percent") == Decimal(1)
    assert scale_of("furlongs") is None
    assert column_fiscal_year("Year ended March 31, 2026") == "FY2025-26"
    assert column_fiscal_year("Note") is None
    from datetime import date
    assert fiscal_year_ending(date(2025, 12, 31)) == "FY2025"
