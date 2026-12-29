"""The coverage row view (`rows_from_schema`) of the real v4 and v4.1 schemas."""

import json
import pathlib

from fdi.modules.facts.domain.factsheet import rows_from_schema

_SCHEMA = json.loads(
    (pathlib.Path(__file__).resolve().parents[4]
     / "docs" / "architecture" / "field-extraction-schema.v4.json").read_text("utf-8")
)


def test_rows_from_real_v4_schema():
    statements = rows_from_schema(_SCHEMA)
    assert len(statements) == 4
    all_tags = [r["tag"] for st in statements for r in st["rows"]]
    assert len(all_tags) >= 400  # ~508 tags
    assert all(r["origin"] in ("extracted", "derived")
               for st in statements for r in st["rows"])
