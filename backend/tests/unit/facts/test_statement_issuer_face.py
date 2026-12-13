"""The issuer's OWN face, whole -- F-FA-1 (live eval 2026-12-13).

Reliance Industries' FY2025-26 report reproduces the consolidated statements of
two subsidiaries (Reliance Retail Ventures Limited, Jio Platforms Limited) on
PDF pages 144-146, each page headed by the subsidiary's name. Those faces print
every Schedule III line on ONE table and scored 6 anchors; RIL's own P&L on
p101 is split by OCR into two tables on the same page -- the body (5 anchors)
and a continuation carrying attribution and EPS -- so the subsidiary won and
every RIL consolidated P&L fact was the subsidiary's (0/12 against ground
truth; EPS 19.59 for 59.69).

The fixtures below copy those OCR shapes: a `pageHeader` naming the entity
above a statement, and one statement printed as two tables that share a header
row with nothing in between."""

from fdi.modules.facts.domain.fog.build import build_fog, build_note_index, build_statement_index


def _cell(r: int, c: int, text: str) -> dict[str, object]:
    return {"row_index": r, "column_index": c, "content": text}


def _para(page: int, offset: int, role: str, text: str) -> dict[str, object]:
    return {
        "content": text, "role": role,
        "bounding_regions": [{"page_number": page}],
        "spans": [{"offset": offset, "length": len(text)}],
    }


_HEADER = [_cell(0, 0, ""), _cell(0, 1, "Notes"), _cell(0, 2, "2025-26"),
           _cell(0, 3, "(₹ in crore) 2024-25")]


def _table(page: int, offset: int, rows: list[tuple[str, str]]) -> dict[str, object]:
    cells = list(_HEADER)
    for r, (label, value) in enumerate(rows, start=1):
        cells += [_cell(r, 0, label), _cell(r, 1, ""), _cell(r, 2, value), _cell(r, 3, value)]
    return {
        "bounding_regions": [{"page_number": page}],
        "spans": [{"offset": offset, "length": 100}],
        "cells": cells,
    }


# RIL p101, body: five anchors, foots on "profit before share of profit".
_OWN_BODY = [
    ("Revenue from Operations", "1,000"),
    ("Total Income", "1,100"),
    ("Total Expenses", "900"),
    ("Profit Before Share of Profit / (Loss) of Associates and Tax", "200"),
    ("Profit After Tax", "150"),
    ("Profit for the year", "160"),
]
# RIL p101, continuation: attribution and EPS -- the "earnings per" anchor.
_OWN_TAIL = [
    ("a) Owners of the Company", "140"),
    ("Earnings Per Equity Share of Face Value of ₹ 10 each", ""),
    ("Basic (in ₹)", "59.69"),
    ("Diluted (in ₹)", "59.69"),
]
# RRVL p145: one table carrying all six anchors.
_SUBSIDIARY = [*_OWN_BODY, ("Basic Earnings per share (in ₹)", "19.59")]

_BASIS = {
    "default_basis": "unknown",
    "regions": [{"basis": "consolidated", "start_page": 94, "end_page": 147}],
}
_ISSUER = "Reliance Industries Limited"


def _ril_shaped_ocr() -> dict[str, object]:
    return {
        "paragraphs": [
            _para(101, 1000, "pageHeader", "Consolidated Financial Statements"),
            _para(101, 1040, "sectionHeading", "Consolidated Statement of Profit and Loss"),
            _para(101, 1900, "pageFooter", "Reliance Industries Limited"),
            # p145 left half: the subsidiary's own running header.
            _para(145, 5000, "pageHeader", "Reliance Retail Ventures Limited"),
            _para(145, 5040, "sectionHeading",
                  "Consolidated Statement of Profit and Loss For the year ended 31st March, 2026"),
        ],
        "tables": [
            _table(101, 1100, _OWN_BODY),     # 0
            _table(101, 1500, _OWN_TAIL),     # 1
            _table(145, 5100, _SUBSIDIARY),   # 2
        ],
    }


def _pl(index: dict[str, object]) -> dict[str, object]:
    return next(s for s in index["statements"] if s["statement"] == "profit_and_loss")


# --- (a) a statement headed by ANOTHER entity is not the issuer's face ---------

def test_a_face_headed_by_another_entity_is_not_the_issuers_face():
    index = build_statement_index(_ril_shaped_ocr(), _BASIS, issuer_name=_ISSUER)
    pl = _pl(index)
    assert pl["page"] == 101
    assert pl["table_index"] == 0


def test_the_rejected_foreign_face_is_recorded_not_silently_dropped():
    index = build_statement_index(_ril_shaped_ocr(), _BASIS, issuer_name=_ISSUER)
    assert index["foreign"] == [{
        "basis": "consolidated", "statement": "profit_and_loss", "page": 145,
        "table_index": 2, "entity": "Reliance Retail Ventures Limited",
    }]


def test_a_header_naming_the_issuer_itself_is_its_own_face():
    """REMC prints "REMC LIMITED" over its own cash flow; spelling and case vary."""
    ocr = _ril_shaped_ocr()
    paragraphs = ocr["paragraphs"]
    assert isinstance(paragraphs, list)
    paragraphs[3] = _para(145, 5000, "pageHeader", "RELIANCE INDUSTRIES LTD.")
    pl = _pl(build_statement_index(ocr, _BASIS, issuer_name=_ISSUER))
    assert pl["page"] == 145


def test_a_header_naming_no_entity_does_not_exclude_a_face():
    """"Consolidated Financial Statements" and "TATA CONSULTANCY SERVICES" (no
    legal form) name no other entity."""
    ocr = _ril_shaped_ocr()
    paragraphs = ocr["paragraphs"]
    assert isinstance(paragraphs, list)
    paragraphs[3] = _para(145, 5000, "pageHeader", "Consolidated Financial Statements")
    pl = _pl(build_statement_index(ocr, _BASIS, issuer_name=_ISSUER))
    assert pl["page"] == 145


def test_an_unknown_issuer_excludes_nothing():
    """With no issuer name there is nothing to compare a header against."""
    pl = _pl(build_statement_index(_ril_shaped_ocr(), _BASIS))
    assert pl["page"] == 145


def test_a_running_footer_or_another_pages_header_does_not_govern_a_table():
    """Only headings ABOVE the table on its own page, back to that page's
    header, govern it. p145's two-up spread prints RIL's footer (left page)
    before the subsidiary's header (right page) -- the footer must not count."""
    ocr = _ril_shaped_ocr()
    paragraphs = ocr["paragraphs"]
    assert isinstance(paragraphs, list)
    paragraphs.insert(3, _para(145, 4990, "pageFooter", "Reliance Industries Limited"))
    index = build_statement_index(ocr, _BASIS, issuer_name=_ISSUER)
    assert _pl(index)["page"] == 101


# --- (b) one face printed as several tables on its page -----------------------

def test_a_face_split_across_tables_on_its_page_carries_its_continuation():
    index = build_statement_index(_ril_shaped_ocr(), _BASIS, issuer_name=_ISSUER)
    assert _pl(index)["continuation_indices"] == [1]


def test_the_continuations_rows_become_face_line_items_with_their_own_table():
    ocr = _ril_shaped_ocr()
    si = build_statement_index(ocr, _BASIS, issuer_name=_ISSUER)
    fog = build_fog(ocr, si, build_note_index(ocr, _BASIS), doc_id="doc-1")
    items = [i for i in fog["bases"]["consolidated"]["line_items"] if i["origin"] == "face"]
    basic = next(i for i in items if i["label"] == "Basic (in ₹)")
    assert basic["current"] == 59.69
    assert basic["table_index"] == 1
    assert basic["page"] == 101
    ids = [i["id"] for i in items]
    assert len(ids) == len(set(ids))
    assert [i["table_index"] for i in items] == [0] * len(_OWN_BODY) + [1] * 3


def test_a_table_after_a_heading_is_a_new_statement_not_a_continuation():
    """p145 prints RRVL's P&L and Jio Platforms' balance sheet side by side;
    the second is introduced by its own header and must not be glued on."""
    ocr = _ril_shaped_ocr()
    paragraphs = ocr["paragraphs"]
    assert isinstance(paragraphs, list)
    paragraphs.append(_para(101, 1400, "pageHeader", "Jio Platforms Limited"))
    paragraphs.sort(key=lambda p: (p["bounding_regions"][0]["page_number"],
                                   p["spans"][0]["offset"]))
    pl = _pl(build_statement_index(ocr, _BASIS, issuer_name=_ISSUER))
    assert pl["continuation_indices"] == []


def test_a_table_with_a_different_header_row_is_not_a_continuation():
    ocr = _ril_shaped_ocr()
    tables = ocr["tables"]
    assert isinstance(tables, list)
    signatures = {
        "bounding_regions": [{"page_number": 101}],
        "spans": [{"offset": 1500, "length": 50}],
        "cells": [_cell(0, 0, "As per our Report of even date"),
                  _cell(0, 3, "For and on behalf of the Board")],
    }
    tables[1] = signatures
    pl = _pl(build_statement_index(ocr, _BASIS, issuer_name=_ISSUER))
    assert pl["continuation_indices"] == []


def test_a_unit_caption_printed_only_over_the_first_part_still_links_them():
    """RIL's standalone P&L (p59) prints "(₹ in crore) 2024-25" over the body
    but plain "2024-25" over the EPS continuation."""
    ocr = _ril_shaped_ocr()
    tables = ocr["tables"]
    assert isinstance(tables, list)
    tail = _table(101, 1500, _OWN_TAIL)
    cells = tail["cells"]
    assert isinstance(cells, list)
    cells[3] = _cell(0, 3, "2024-25")
    tables[1] = tail
    pl = _pl(build_statement_index(ocr, _BASIS, issuer_name=_ISSUER))
    assert pl["continuation_indices"] == [1]


def test_a_continuation_never_crosses_a_page():
    ocr = _ril_shaped_ocr()
    tables = ocr["tables"]
    assert isinstance(tables, list)
    tables[1] = _table(102, 1500, _OWN_TAIL)
    pl = _pl(build_statement_index(ocr, _BASIS, issuer_name=_ISSUER))
    assert pl["continuation_indices"] == []


# --- the stage hands the issuer artifact's name to the index ------------------

async def test_the_stage_reads_the_issuers_name_from_the_issuer_artifact():
    from fdi.modules.documents import StageContext
    from fdi.modules.facts.stages.statement_index import StatementIndexStage

    artifacts: dict[str, object] = {
        "ocr": _ril_shaped_ocr(), "structure": {}, "basis": _BASIS,
        "issuer": {"issuer_name": _ISSUER, "cin": "L17110MH1973PLC019786"},
    }

    async def read(_doc_id: str, stage: str) -> object:
        return artifacts[stage]

    index = await StatementIndexStage().run(StageContext(doc_id="d", read_artifact=read))
    assert isinstance(index, dict)
    assert _pl(index)["page"] == 101


async def test_an_issuer_artifact_without_a_name_excludes_nothing():
    """An unidentified Report: `issuer_name` is absent or null."""
    from fdi.modules.documents import StageContext
    from fdi.modules.facts.stages.statement_index import StatementIndexStage

    artifacts: dict[str, object] = {
        "ocr": _ril_shaped_ocr(), "structure": {}, "basis": _BASIS,
        "issuer": {"issuer_name": None},
    }

    async def read(_doc_id: str, stage: str) -> object:
        return artifacts[stage]

    index = await StatementIndexStage().run(StageContext(doc_id="d", read_artifact=read))
    assert isinstance(index, dict)
    assert index["foreign"] == []
