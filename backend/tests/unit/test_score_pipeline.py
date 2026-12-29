"""The baseline scorer reads BOTH shapes -- today's extraction record and
tomorrow's FOG -- so the cutover comparison is apples to apples."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))

from score_pipeline import (  # noqa: E402
    details,
    extraction_basis,
    facts_from_extraction,
    facts_from_fog,
    main,
    report,
)

from fdi.modules.evaluation.domain.scoring import GroundTruth, score_document  # noqa: E402
from fdi.modules.extraction.domain.extractor import build_extraction_record  # noqa: E402

_RECORD = {
    "schema_version": 1,
    "fields": [
        {"tag": "RFOGRS", "value": 255324.0, "answered": True},
        {"tag": "TOTFC", "value": {"current": 800.0, "prior": 700.0}, "answered": True},
        {"tag": "PBTR", "value": None, "answered": True},
        {"field_name": "no tag here", "value": 5.0, "answered": True},
    ],
}


def test_extraction_record_flattens_to_a_tag_map():
    facts = facts_from_extraction(_RECORD)
    assert facts["RFOGRS"] == 255324.0
    assert facts["TOTFC"] == {"current": 800.0, "prior": 700.0}


def test_a_null_value_is_absent_not_a_zero():
    """Collapsing null to 0.0 would turn every missed field into a wrong one."""
    assert "PBTR" not in facts_from_extraction(_RECORD)


def test_a_field_without_a_tag_is_skipped():
    facts = facts_from_extraction(_RECORD)
    assert len(facts) == 2


def test_malformed_record_yields_empty_never_raises():
    assert facts_from_extraction({}) == {}
    assert facts_from_extraction({"fields": "nope"}) == {}


def test_fog_returns_empty_until_mapping_exists():
    """Phase 2 emits no MAPS_TO edges; the scorer must say 'nothing', not crash."""
    assert facts_from_fog({"bases": {"consolidated": {"edges": []}}}, basis="consolidated") == {}


def test_report_renders_a_row_per_ground_truth_file():
    gt = GroundTruth("TCS", "FY2025-26", "consolidated", "profit_and_loss",
                     {"RFOGRS": 255324.0}, ("EXCHEXP",))
    score = score_document(gt, {"RFOGRS": 255324.0})
    text = report([(gt, score)])
    assert "TCS" in text
    assert "profit_and_loss" in text
    assert "100.0%" in text


def test_report_of_nothing_is_a_message_not_a_crash():
    assert "no ground truth" in report([]).lower()


def test_an_extraction_record_declares_which_basis_it_speaks_for():
    """One extraction record is ONE statement set. Scoring it against every
    ground-truth file credits a consolidated run against the standalone truth
    too, and labels the row `standalone` -- a number that does not respect its
    own label."""
    assert extraction_basis({"basis": "consolidated"}, None) == "consolidated"


def test_the_basis_flag_overrides_the_record():
    assert extraction_basis({"basis": "consolidated"}, "standalone") == "standalone"


def test_an_undeclared_basis_stays_unknown_rather_than_being_guessed():
    """A guess here would put a lie into the baseline the project is gated on."""
    assert extraction_basis({}, None) is None
    assert extraction_basis({"basis": ""}, None) is None
    assert extraction_basis({"basis": 7}, None) is None


GT_DIR = Path(__file__).resolve().parents[3] / "docs" / "groundtruth"


def _run_record(basis: str, values: dict[str, object]) -> dict[str, object]:
    """What `GET /extractions/{id}/reports/{doc_id}/record` returns."""
    record = build_extraction_record(
        doc_id="d", doc_key="k", version=1,
        results=[{"field_name": t, "tag": t, "origin": "extracted", "value": v,
                  "status": "extracted", "source": {"page": 1}, "confidence": 0.9}
                 for t, v in values.items()])
    return {**record, "basis": basis}


def _score(monkeypatch, capsys, tmp_path, flag: str, body: object, *argv: str) -> str:
    path = tmp_path / "in.json"
    path.write_text(json.dumps(body), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["score_pipeline.py", "--gt-dir", str(GT_DIR),
                                      flag, str(path), *argv])
    main()
    return capsys.readouterr().out


def test_an_extraction_run_record_is_scored_on_its_own_basis(monkeypatch, capsys, tmp_path):
    out = _score(monkeypatch, capsys, tmp_path, "--extraction",
                 _run_record("standalone", {"TOTRNOTINR": 230974, "CT": 1.0, "DT": None,
                                            "EPSB": "135.70"}),
                 "--issuer", "TCS", "--detail")
    total = next(line for line in out.splitlines() if line.startswith("TOTAL"))
    assert total.split()[1:] == ["9.1%", "50.0%", "1", "1", "9", "0"]
    assert "TCS      consolidated" not in out
    assert "WRONG  TCS standalone profit_and_loss CT: expected 14178.0, got 1.0" in out
    assert "MISSED TCS standalone profit_and_loss DT: expected -468.0, got None" in out
    # A number read as text scores as missed, and the list says so.
    assert "EPSB: expected 135.7, got '135.70'" in out


def test_unlabelled_ground_truth_is_scored_against_the_named_basis(monkeypatch, capsys, tmp_path):
    record = _run_record("standalone", {"PBTR": 10162.5})
    facts = {"bases": {"standalone": {"PBTR": {"current": "10162.50", "prior": None}}}}
    args = ("--issuer", "REMC")
    assert "no ground truth" in _score(monkeypatch, capsys, tmp_path, "--extraction", record, *args)
    for flag, body in (("--extraction", record), ("--facts", facts)):
        out = _score(monkeypatch, capsys, tmp_path, flag, body, *args,
                     "--unlabelled-as", "standalone")
        assert "11.1%  100.0%    1      0     8" in out


def test_details_lists_nothing_for_a_correct_value():
    gt = GroundTruth("TCS", "FY2025-26", "consolidated", "profit_and_loss", {"CT": 5.0}, ())
    assert details(gt, {"CT": {"current": 5.0, "prior": 4.0}}) == []
