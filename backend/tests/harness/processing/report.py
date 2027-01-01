"""A made-up 6-page annual report: `report.pdf`, and what OCR reads off it.

Both come from `PAGES`, so they agree. The company does not exist. After
changing `PAGES`, write the PDF again from `backend/`:

    uv run python -m tests.harness.processing.report
"""

from dataclasses import dataclass
from pathlib import Path

REPORT_CIN = "L29100MH1998PLC123456"
PDF_PATH = Path(__file__).with_name("report.pdf")


@dataclass(frozen=True)
class Text:
    content: str
    role: str | None = None  # Azure's paragraph role; None is body text


@dataclass(frozen=True)
class Table:
    rows: tuple[tuple[str, ...], ...]


_YEARS = ("As at March 31, 2025", "As at March 31, 2024")
_PERIODS = ("Year ended March 31, 2025", "Year ended March 31, 2024")

# Rows such as "Sundry adjustments" match no concept by name, so the mapping
# step has something to ask the model.
PAGES: tuple[tuple[Text | Table, ...], ...] = (
    (
        Text("Annual Report 2024-25", "title"),
        Text("Meridian Harness Components Limited"),
        Text(f"CIN: {REPORT_CIN}"),
        Text("Registered Office: 14 Mill Lane, Pune 411001"),
    ),
    (
        Text("Directors' Report", "sectionHeading"),
        Text("The Directors of Meridian Harness Components Limited present the annual "
             "report for the financial year ended March 31, 2025."),
        Text("Dividend", "sectionHeading"),
        Text("The Board recommends a dividend of 2 rupees per equity share."),
    ),
    (
        Text("Independent Auditor's Report on the Standalone Financial Statements",
             "sectionHeading"),
        Text("We have audited the standalone financial statements of Meridian Harness "
             "Components Limited, which give a true and fair view."),
    ),
    (
        Text("Standalone Balance Sheet", "sectionHeading"),
        Text("(Rs. in crore)"),
        Table((
            ("Particulars", "Note", *_YEARS),
            ("Property, plant and equipment", "1", "420", "390"),
            ("Total non-current assets", "", "420", "390"),
            ("Inventories", "", "110", "100"),
            ("Sundry adjustments on consignment", "", "20", "10"),
            ("Total current assets", "", "130", "110"),
            ("Total assets", "", "550", "500"),
            ("Equity share capital", "", "100", "100"),
            ("Other equity", "", "300", "260"),
            ("Total equity", "", "400", "360"),
            ("Trade payables", "", "150", "140"),
            ("Total current liabilities", "", "150", "140"),
            ("Total equity and liabilities", "", "550", "500"),
        )),
    ),
    (
        Text("Standalone Statement of Profit and Loss", "sectionHeading"),
        Text("(Rs. in crore)"),
        Table((
            ("Particulars", "Note", *_PERIODS),
            ("Revenue from operations", "", "900", "820"),
            ("Other income", "", "10", "8"),
            ("Total income", "", "910", "828"),
            ("Charges for moulds on loan", "", "760", "700"),
            ("Total expenses", "", "760", "700"),
            ("Profit before tax", "", "150", "128"),
            ("Tax expense", "", "38", "32"),
            ("Profit for the year", "", "112", "96"),
        )),
    ),
    (
        Text("Notes to the Standalone Financial Statements", "sectionHeading"),
        Text("These notes form part of the financial statements."),
        Text("1. Property, plant and equipment", "sectionHeading"),
        Text("Assets are carried at cost less accumulated depreciation."),
        Table((
            ("Particulars", *_YEARS),
            ("Buildings", "200", "190"),
            ("Jigs held by vendors", "220", "200"),
            ("Total", "420", "390"),
        )),
    ),
)

_WIDTH, _HEIGHT = 8.5, 11.0  # inches, as Azure reports a PDF page
_POLYGON = [1.0, 1.0, 7.5, 1.0, 7.5, 1.3, 1.0, 1.3]


def analyze_result() -> dict[str, object]:
    """What Document Intelligence's layout model returns for the report."""
    content = ""
    pages: list[dict[str, object]] = []
    paragraphs: list[dict[str, object]] = []
    tables: list[dict[str, object]] = []

    def add(text: str) -> dict[str, int]:
        nonlocal content
        span = {"offset": len(content), "length": len(text)}
        content += text + "\n"
        return span

    for number, blocks in enumerate(PAGES, start=1):
        page_start = len(content)
        where = [{"pageNumber": number, "polygon": _POLYGON}]
        for block in blocks:
            if isinstance(block, Text):
                paragraph: dict[str, object] = {
                    "content": block.content, "spans": [add(block.content)],
                    "boundingRegions": where,
                }
                if block.role is not None:
                    paragraph["role"] = block.role
                paragraphs.append(paragraph)
                continue
            table_start = len(content)
            cells: list[dict[str, object]] = [
                {"rowIndex": r, "columnIndex": c, "content": text, "spans": [add(text)],
                 "boundingRegions": where, **({"kind": "columnHeader"} if r == 0 else {})}
                for r, row in enumerate(block.rows) for c, text in enumerate(row)
            ]
            tables.append({
                "rowCount": len(block.rows), "columnCount": len(block.rows[0]), "cells": cells,
                "spans": [{"offset": table_start, "length": len(content) - table_start}],
                "boundingRegions": where,
            })
        pages.append({
            "pageNumber": number, "width": _WIDTH, "height": _HEIGHT, "unit": "inch",
            "spans": [{"offset": page_start, "length": len(content) - page_start}],
            "lines": [], "words": [],
        })
    return {
        "apiVersion": "2024-11-30", "modelId": "prebuilt-layout",
        "stringIndexType": "textElements", "contentFormat": "text", "content": content,
        "pages": pages, "paragraphs": paragraphs, "tables": tables,
    }


def build_pdf() -> bytes:
    """The report as a plain PDF: one Helvetica line per paragraph or row."""

    def page_stream(blocks: tuple[Text | Table, ...]) -> bytes:
        lines = [line for block in blocks for line in (
            [block.content] if isinstance(block, Text)
            else ["   ".join(cell for cell in row if cell) for row in block.rows])]
        shown = "".join(
            "({}) Tj T*\n".format(
                line.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)"))
            for line in lines)
        return f"BT /F1 9 Tf 14 TL 40 740 Td\n{shown}ET".encode("ascii")

    kids = " ".join(f"{4 + 2 * i} 0 R" for i in range(len(PAGES)))
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {len(PAGES)} >>".encode(),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for i, blocks in enumerate(PAGES):
        stream = page_stream(blocks)
        objects += [
            (f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {5 + 2 * i} 0 R "
             "/Resources << /Font << /F1 3 0 R >> >> >>").encode(),
            b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream),
        ]
    # The comment's zero byte makes git keep the file as binary, line ends and all.
    pdf = b"%PDF-1.4\n%\x00\xe2\xe3\n"
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(pdf))
        pdf += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    xref = len(pdf)
    pdf += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    pdf += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    return pdf + (b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n"
                  % (len(objects) + 1, xref))


if __name__ == "__main__":
    PDF_PATH.write_bytes(build_pdf())
else:
    REPORT_PDF = PDF_PATH.read_bytes()
