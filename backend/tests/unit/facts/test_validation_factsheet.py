"""Pure validation."""

from fdi.modules.facts.domain.validation import validate


def _v(**kw):
    return {t: {"value": val, "confidence": c} for t, (val, c) in kw.items()}


def test_reconciliation_pass_within_tolerance():
    vals = _v(TOTCAR=(100.0, 0.9), TOTA=(100.4, 0.9))
    [r] = [x for x in validate(vals, tolerance=1.0) if x["rule_id"] == "recon_current_assets"]
    assert r["passed"] is True
    assert r["kind"] == "reconciliation"
    assert r["severity"] == "error"


def test_reconciliation_fail_outside_tolerance_reports_delta():
    vals = _v(TOTCAR=(100.0, 0.9), TOTA=(90.0, 0.9))
    [r] = [x for x in validate(vals) if x["rule_id"] == "recon_current_assets"]
    assert r["passed"] is False
    assert r["delta"] == 10.0
    assert r["expected"] == 100.0 and r["actual"] == 90.0


def test_identity_check_present_when_tags_present():
    vals = _v(TOTNCNCA=(300.0, 0.9), TOTL=(180.0, 0.9), TOTEQNR=(120.0, 0.9))
    [r] = [x for x in validate(vals) if x["rule_id"] == "identity_balance_sheet"]
    assert r["passed"] is True  # 300 == 180 + 120
    assert r["severity"] == "warn"


def test_negative_total_flagged():
    vals = _v(TOTL=(-5.0, 0.9))
    dom = [x for x in validate(vals) if x["kind"] == "domain"]
    assert any(x["tags"] == ["TOTL"] and not x["passed"] for x in dom)


def test_missing_inputs_skip_rule_no_false_failure():
    assert [x for x in validate(_v(TOTCAR=(100.0, 0.9))) if x["kind"] == "reconciliation"] == []
