"""Pure coverage report (M4)."""

from fdi.modules.facts.domain.coverage import coverage_report

_STATEMENTS = [{
    "sheet": "S", "statement": "assets",
    "rows": [
        {"tag": "A", "origin": "extracted", "excluded": False, "is_section_header": False},
        {"tag": "B", "origin": "extracted", "excluded": False, "is_section_header": False},
        {"tag": "SUB", "origin": "derived", "excluded": False, "is_section_header": False},
        {"tag": "GONE", "origin": "extracted", "excluded": True, "is_section_header": False},
        {"tag": None, "origin": "section", "excluded": False, "is_section_header": True},
    ],
}]


def test_coverage_classifies_found_derived_missing():
    facts = {
        "A": {"value": 10.0, "origin": "extracted"},
        "SUB": {"value": 10.0, "origin": "derived"},
        # B absent, SUB present
    }
    rep = coverage_report(_STATEMENTS, facts)
    t = rep["totals"]
    assert t["expected"] == 3  # A, B, SUB (GONE excluded, section header skipped)
    assert t["found_extracted"] == 1  # A
    assert t["derived_ok"] == 1  # SUB
    assert t["missing_extracted"] == 1  # B
    assert "B" in rep["missing_extracted"]
    assert 0 <= t["completeness_pct"] <= 100
