"""Extraction run export (#87): CSV and XLSX of Reports x Fields, guarded
against spreadsheet formula injection, and the draft snapshot round trip."""

import csv
import io
import zipfile
from datetime import UTC, datetime

from fdi.modules.extraction.domain.schema.parsing import field_from_mapping, group_from_mapping
from fdi.modules.extraction.services.runs import ExtractionService
from fdi.modules.extraction.services.schema_values import DraftView, draft_snapshot, snapshot_view
from fdi.modules.extraction.services.values import FieldColumn, ReportRow, ResultTable, ValueView


def _value(field_id: str, value: object) -> ValueView:
    return ValueView(field_id=field_id, status="extracted", value=value, value_as_read=value,
                     confidence=0.9, basis=None, read_id="r", provenance={}, problems=(),
                     review=None)


def _table(**kwargs: object) -> ResultTable:
    columns = (
        FieldColumn("f1", "=Revenue", "REV", "extracted", "decimal", "INR crore"),
        FieldColumn("f2", "Auditor", "AUD", "extracted", "string", None),
        FieldColumn("f3", "Loss", None, "extracted", "decimal", None),
    )
    rows = (ReportRow(
        doc_id="d1", doc_key="+acme-2025", fiscal_year="FY2024-25", company_id="c1",
        values=(_value("f1", {"current": 1000.5, "prior": 900.0}),
                _value("f2", "=HYPERLINK(\"http://x\")"), _value("f3", -12.5)),
    ),)
    return ResultTable(schema_id="s", version=None, columns=columns, rows=rows,
                       is_draft=bool(kwargs.get("is_draft", False)))


def test_csv_guards_text_and_keeps_numbers() -> None:
    lines = list(csv.reader(io.StringIO(ExtractionService.to_csv(_table()))))
    assert lines[0] == ["report_id", "doc_key", "fiscal_year", "'=Revenue [REV]",
                        "Auditor [AUD]", "Loss"]
    assert lines[1] == ["d1", "'+acme-2025", "FY2024-25", "1000.5",
                        "'=HYPERLINK(\"http://x\")", "-12.5"]


def test_xlsx_writes_strings_never_formulas() -> None:
    data = ExtractionService.to_xlsx(_table(is_draft=True))
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        sheet = z.read("xl/worksheets/sheet1.xml").decode()
        strings = z.read("xl/sharedStrings.xml").decode()
        workbook = z.read("xl/workbook.xml").decode()
    assert "<f>" not in sheet, "no cell is a formula"
    assert "'=HYPERLINK" in strings
    assert "<v>1000.5</v>" in sheet and "<v>-12.5</v>" in sheet, "numbers stay numbers"
    assert "Draft results" in workbook


def test_a_draft_snapshot_reads_back_as_the_same_fields() -> None:
    group = group_from_mapping({"key": "pl", "title": "P&L", "retrieval_query": "revenue"})
    fields = (
        field_from_mapping({"name": "Revenue", "tag": "REV", "group": "pl"},
                           field_id="11111111-1111-1111-1111-111111111111"),
        field_from_mapping({"name": "Total", "tag": "TOT", "origin": "derived",
                            "derivation": {"inputs": ["REV"]}},
                           field_id="22222222-2222-2222-2222-222222222222"),
    )
    from fdi.modules.extraction.domain.schema.diff import diff_fields

    draft = DraftView(schema_id="s", revision=7, base_version=2, review_threshold=0.7,
                      groups=(group,), fields=fields, changes=diff_fields((), fields),
                      unpublished=True)
    snap = draft_snapshot(draft)
    at = datetime(2026, 11, 30, tzinfo=UTC)
    view = snapshot_view("s", snap, at)
    assert view.fields == fields
    assert view.groups == (group,)
    assert view.review_threshold == 0.7
    assert set(view.definition_hashes) == {f.field_id for f in fields}
    assert snap["revision"] == 7 and snap["base_version"] == 2
    assert view.summary.version == 0
