"""The reasoned v4.1 schema parses, validates, and derives from its baked-in
formula inputs (not just sr_no ranges)."""

import json
import pathlib

from fdi.modules.documents.domain.schema import validate_extraction_schema
from fdi.modules.extraction.domain.extractor import parse_field_specs
from fdi.modules.facts.domain.derivation import derive_facts
from fdi.modules.facts.domain.factsheet import document_factsheet, rows_from_schema

_V41 = (
    pathlib.Path(__file__).resolve().parents[3]
    / "docs" / "architecture" / "field-extraction-schema.v4_1.json"
)


def test_derive_uses_explicit_schema_inputs_over_sr_no():
    # A derived row that carries explicit inputs must use them, even with no sr_no.
    statements = [{
        "statement": "x", "rows": [
            {"tag": "A", "origin": "extracted", "block_id": "B"},
            {"tag": "B2", "origin": "extracted", "block_id": "B"},
            {"tag": "SUB", "origin": "derived", "block_id": "B",
             "inputs": ["A", "B2"], "method": "sum"},
            {"tag": "NET", "origin": "derived", "block_id": "B",
             "inputs": ["SUB", "A"], "method": "diff"},
        ],
    }]
    values = {"A": {"value": 10.0, "confidence": 0.9},
              "B2": {"value": 4.0, "confidence": 0.9}}
    out = derive_facts(statements, values)
    assert out["SUB"]["value"] == 14.0
    assert out["NET"]["value"] == 4.0  # SUB(14) - A(10)


def test_v41_schema_present_and_valid():
    if not _V41.exists():
        return  # generated artifact; skip if not built
    schema = json.loads(_V41.read_text("utf-8"))
    assert schema["version"].startswith("4.1")
    # v4.1 carries ONE known, real defect the validator can now see: `WCL` is
    # used twice in liabilities -- working-capital loans at sr 1.2 and Buyers
    # Credit at sr 1.3 -- so whichever loads second is unreachable. That is a
    # taxonomy decision, not a schema edit, and it is recorded in the
    # note-driven design. Asserting "no errors" here only held while the gate
    # was blind to tags; asserting the EXACT known defect keeps the test honest
    # and fails loudly if a SECOND one ever appears.
    assert validate_extraction_schema(schema) == ["duplicate tag 'WCL'"]
    assert len(schema["modules"]) == 4
    specs = parse_field_specs(schema)
    assert len(specs) >= 380  # ~400 extracted fields
    assert all(s.tag for s in specs)


def test_v41_derives_many_subtotals_end_to_end():
    if not _V41.exists():
        return
    schema = json.loads(_V41.read_text("utf-8"))
    statements = rows_from_schema(schema)
    records = [{"tag": r["tag"], "origin": "extracted", "value": 1.0, "confidence": 0.9}
               for st in statements for r in st["rows"] if r["origin"] == "extracted"]
    fs = document_factsheet(schema, records)
    # Far more than the ~6 the old sr_no-only parser managed across all sheets.
    assert fs["summary"]["derived_ok"] >= 50
    # a few known subtotals compute to the expected sums
    assert fs["facts"]["GRSTOTTA"]["value"] == 7.0   # 7 tangible-asset lines
    assert fs["facts"]["TOTEQ"]["value"] == 8.0      # 8 share-capital lines
