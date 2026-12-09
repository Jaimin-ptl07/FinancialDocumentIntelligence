"""Research reports' body, rule and renderings (fdi.modules.research.domain.report, S8):
every figure a report prints is a verified Claim's value the paragraph cites,
nothing unverified is presented as a conclusion, and the exports cite every
figure to its Report, page and line."""

from fdi.modules.research.domain.report import (
    Citation,
    ReportKind,
    body_from_dict,
    body_from_model,
    body_to_dict,
    deterministic_body,
    number_claims,
    render_html,
    render_markdown,
    validate_body,
)

REVENUE = {"text": "Revenue from operations was ₹2,67,021 crore in FY2025-26",
           "kind": "figure", "status": "verified", "value": "2,67,021", "unit": "crore",
           "concept": "RFOGRS", "fiscal_year": "FY2025-26", "basis": "consolidated",
           "evidence_ids": ["doc:fact:consolidated:RFOGRS"]}
MARGIN = {"text": "PAT margin was 18.52% in FY2025-26", "kind": "figure",
          "status": "verified", "value": "18.5205", "unit": "percent", "metric": "pat_margin",
          "fiscal_year": "FY2025-26", "basis": "consolidated", "evidence_ids": []}
WHY = {"text": "Other income rose on higher treasury yields", "kind": "qualitative",
       "status": "verified", "evidence_ids": ["doc:note:consolidated:24"]}
WRONG = {"text": "Profit was ₹52,000 crore", "kind": "figure", "status": "contradicted",
         "value": "52,000", "reason": "the Evidence states 49,454"}
SNAPSHOTS = {"doc:fact:consolidated:RFOGRS": Citation(
    evidence_id="doc:fact:consolidated:RFOGRS", doc_key="acme-2026", fiscal_year="FY2025-26",
    page=4, section="Statement of Profit and Loss", row_label="Revenue from operations")}


def _numbered():  # type: ignore[no-untyped-def]
    return number_claims([{"title": "Profitability", "claims": [REVENUE, MARGIN, WRONG]},
                          {"title": "Other income", "claims": [WHY, dict(REVENUE)]}],
                         SNAPSHOTS)


def test_only_verified_claims_are_numbered_each_once_the_rest_listed_apart() -> None:
    claims, not_verified = _numbered()
    assert [(c.n, c.text) for c in claims] == [
        (1, REVENUE["text"]), (2, MARGIN["text"]), (3, WHY["text"])]
    assert claims[0].citations[0].page == 4 and claims[0].finding == "Profitability"
    assert not_verified == [{"text": WRONG["text"], "status": "contradicted",
                             "reason": "the Evidence states 49,454"}]


def test_the_deterministic_body_passes_the_rule_by_construction() -> None:
    claims, nv = _numbered()
    body = deterministic_body(ReportKind.FINANCIAL_ANALYSIS, "ACME FY26", claims, nv)
    assert validate_body(body) == []
    figures = next(s for s in body.sections if s.heading == "Figures").tables[0]
    assert figures.columns == ("Measure", "FY2025-26")
    assert {r[0] for r in figures.rows} == {"RFOGRS", "pat_margin"}


def test_a_model_body_with_an_unverified_figure_is_rejected() -> None:
    claims, nv = _numbered()
    body = body_from_model({"title": "ACME", "sections": [{"heading": "Profit", "paragraphs": [
        {"text": "Revenue was ₹2,67,021 crore [1] and profit ₹52,000 crore.", "claims": [1]}]}]},
        kind=ReportKind.FINANCIAL_ANALYSIS, title="t", claims=claims, not_verified=nv)
    assert body is not None
    problems = validate_body(body)
    assert len(problems) == 1 and "52000" in problems[0]


def test_a_figure_must_be_a_value_of_a_claim_the_paragraph_cites() -> None:
    claims, _ = _numbered()
    body = body_from_model({"sections": [{"heading": "Profit", "paragraphs": [
        {"text": "The margin was 18.5%.", "claims": [1]}]}]},
        kind=ReportKind.CUSTOM, title="t", claims=claims)
    assert body is not None and "18.5" in validate_body(body)[0]
    ok = body_from_model({"sections": [{"heading": "Profit", "paragraphs": [
        {"text": "The margin was 18.5% [2]."}]}]},  # cites by marker
        kind=ReportKind.CUSTOM, title="t", claims=claims)
    assert ok is not None and validate_body(ok) == []


def test_every_paragraph_must_cite_a_claim_that_exists() -> None:
    claims, _ = _numbered()
    body = body_from_model({"sections": [{"heading": "Overview", "paragraphs": [
        {"text": "A strong year."}, {"text": "See [9].", "claims": [9]}]}]},
        kind=ReportKind.CUSTOM, title="t", claims=claims)
    assert body is not None
    problems = validate_body(body)
    assert any("cites no verified Claim" in p for p in problems)
    assert any("do not exist" in p for p in problems)


def test_a_body_survives_its_stored_form() -> None:
    claims, nv = _numbered()
    body = deterministic_body(ReportKind.MULTI_YEAR_COMPARISON, "T", claims, nv)
    assert body_from_dict(body_to_dict(body)) == body


def test_exports_cite_sources_label_unverified_and_escape_report_text() -> None:
    claims, nv = _numbered()
    body = deterministic_body(ReportKind.RISK_SUMMARY, "ACME <b>risks</b>", claims, nv)
    md = render_markdown(body, generated_from="s-1")
    assert md.startswith("# ACME <b>risks</b>")
    assert "## Not verified" in md and WRONG["text"] in md
    assert "1. " + REVENUE["text"] + " -- acme-2026, FY2025-26, page 4" in md
    html = render_html(body)
    assert "<b>risks</b>" not in html and "&lt;b&gt;risks&lt;/b&gt;" in html
    assert 'href="#src-1"' in html and 'id="src-3"' in html
