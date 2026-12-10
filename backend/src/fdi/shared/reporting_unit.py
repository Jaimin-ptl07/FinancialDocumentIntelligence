"""The unit a statement's amounts are printed in, read from the page.

An Indian statement prints its unit ONCE, above the table -- `(₹ crore)`,
`(₹ in lakhs)`, `(Rs. in Lakhs)`, `(All amounts in ₹ crore, unless otherwise
stated)` -- and never beside each figure. A value carried without it cannot be
normalised or compared across Companies: TCS's 2,67,021 is crore, REMC's
14,046.91 is lakh. Azure DI rarely attaches it as the table's caption, so it is
read from the page text immediately before the table, nearest first.

Per-share figures are printed in rupees whatever the statement's header says,
and counts and ratios carry no currency at all; `unit_for_kind` applies that.

Pure (`fdi.core` law): no I/O, deterministic, total.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from typing import Final

# How far before a table its unit line may sit. A unit line is within a few
# lines of the table (title, unit, column header); a page earlier is another
# statement's.
_LOOKBACK_CHARS: Final = 600
_LOOKAHEAD_CHARS: Final = 120

_SCALES: Final[tuple[tuple[str, str, Decimal], ...]] = (
    # (pattern, label word, rupees per printed unit). Longest first, so
    # "lakh crore" is never read as "lakh".
    (r"lakhs?\s+crores?", "lakh crore", Decimal("1000000000000")),
    (r"thousand\s+crores?", "thousand crore", Decimal("10000000000")),
    (r"crores?|cr\.?", "crore", Decimal("10000000")),
    (r"lakhs?|lacs?", "lakh", Decimal("100000")),
    (r"millions?|mn", "million", Decimal("1000000")),
    (r"thousands?|'000s?|000s", "thousand", Decimal("1000")),
)
_CURRENCY: Final = r"(?:₹|rs\.?|inr|rupees)"
# A unit declaration: a currency marker and a scale word, in either order, in
# a short span -- `(₹ crore)`, `₹ in crores`, `Rs. in Lakhs`, `INR million`,
# `amounts in crore of rupees`.
_SCALE_ALT: Final = "|".join(p for p, _, _ in _SCALES)
_UNIT_RE: Final = re.compile(
    rf"{_CURRENCY}[^\n()]{{0,24}}?\b(?P<s1>{_SCALE_ALT})\b"
    rf"|\b(?P<s2>{_SCALE_ALT})\b[^\n()]{{0,12}}?{_CURRENCY}",
    re.IGNORECASE,
)
# A bare `(₹)` -- amounts printed in whole rupees.
_RUPEES_RE: Final = re.compile(rf"\(\s*{_CURRENCY}\s*\)", re.IGNORECASE)


@dataclass(frozen=True)
class ReportingUnit:
    """What one printed figure is denominated in.

    `currency` is None for counts and ratios. `scale` multiplies a printed
    figure into absolute units (rupees for INR). `label` is how it is shown:
    "INR crore", "INR lakh", "INR", "number", "ratio". `printed` is the text it
    was read from, "" when it was inferred from the line's kind. `source` says
    WHERE it was read (`UNIT_FROM_*`), so a unit inherited from a note's
    heading can be told apart from one printed at the table."""

    currency: str | None
    scale: Decimal
    label: str
    # The text it was read from. Not part of a unit's identity: `(₹ crore)`
    # and `(₹ crores)` are the same unit.
    printed: str = field(default="", compare=False)
    # Where it was read. Not part of its identity either: a crore inherited
    # from the note's heading adds to a crore printed at the table.
    source: str = field(default="", compare=False)

    @property
    def known(self) -> bool:
        return self.label != UNKNOWN.label

    @property
    def inherited(self) -> bool:
        return self.source in (UNIT_FROM_NOTE_HEADING, UNIT_FROM_NOTES_DECLARATION)


# Where a unit was read (`ReportingUnit.source`), strongest first.
UNIT_FROM_TABLE: Final = "table"                          # the table's caption or unit line
UNIT_FROM_LINE_KIND: Final = "line_kind"                  # per share / count / ratio
UNIT_FROM_NOTE_HEADING: Final = "note_heading"            # inherited: the note's own unit
UNIT_FROM_NOTES_DECLARATION: Final = "notes_declaration"  # inherited: "All amounts in ..."
UNIT_FROM_NOWHERE: Final = ""                             # unknown

UNKNOWN: Final = ReportingUnit(currency=None, scale=Decimal(1), label="unknown")
RUPEES: Final = ReportingUnit(currency="INR", scale=Decimal(1), label="INR",
                              source=UNIT_FROM_LINE_KIND)
NUMBER: Final = ReportingUnit(currency=None, scale=Decimal(1), label="number",
                              source=UNIT_FROM_LINE_KIND)
RATIO: Final = ReportingUnit(currency=None, scale=Decimal(1), label="ratio",
                             source=UNIT_FROM_LINE_KIND)


def unit_from_text(text: object) -> ReportingUnit | None:
    """The unit a piece of text declares, or None when it declares none. When
    a text declares several, the LAST wins: it is the one nearest the table
    that follows it."""
    if not isinstance(text, str) or not text:
        return None
    found: ReportingUnit | None = None
    for m in _UNIT_RE.finditer(text):
        word = (m.group("s1") or m.group("s2") or "").lower()
        for pattern, label, scale in _SCALES:
            if re.fullmatch(pattern, word, re.IGNORECASE):
                found = ReportingUnit("INR", scale, f"INR {label}", m.group(0).strip(),
                                      UNIT_FROM_TABLE)
                break
    if found is None:
        bare = list(_RUPEES_RE.finditer(text))
        if bare:
            found = ReportingUnit("INR", Decimal(1), "INR", bare[-1].group(0), UNIT_FROM_TABLE)
    return found


def _offset(table: Mapping[str, object]) -> int | None:
    spans = table.get("spans")
    if isinstance(spans, list) and spans and isinstance(spans[0], Mapping):
        offset = spans[0].get("offset")
        if isinstance(offset, int) and not isinstance(offset, bool):
            return offset
    return None


def table_unit(ocr: Mapping[str, object], table_index: int) -> ReportingUnit:
    """The unit the table at `table_index` is printed in: its caption first,
    then the page text just above it. UNKNOWN when neither declares one --
    never a guess, because a wrong scale is a wrong number. Total."""
    tables = ocr.get("tables") if isinstance(ocr, Mapping) else None
    if not isinstance(tables, list) or not (0 <= table_index < len(tables)):
        return UNKNOWN
    table = tables[table_index]
    if not isinstance(table, Mapping):
        return UNKNOWN
    caption = table.get("caption")
    if isinstance(caption, Mapping):
        got = unit_from_text(caption.get("content"))
        if got is not None:
            return got
    content = ocr.get("content")
    offset = _offset(table)
    if isinstance(content, str) and offset is not None:
        # The window runs a little PAST the table's start: Azure DI's table
        # span can begin mid-line, and MEASURED on TCS FY2024-25 it split
        # `(₹ c|rore)` across the boundary, losing every face unit. The header
        # row itself sometimes carries the unit too (`Particulars | ₹ crore`).
        window = content[max(0, offset - _LOOKBACK_CHARS):offset + _LOOKAHEAD_CHARS]
        got = unit_from_text(window)
        if got is not None:
            return got
    return UNKNOWN


# -- a note table with no unit line of its own (#68) ---------------------------
#
# An Indian report's note prints its unit once, under its heading
# (`14) Employee benefits` / `(₹ crore)`), and its later tables sit mid-page
# with none of their own; some reports instead declare one unit for all the
# notes (`All amounts in ₹ crore, unless otherwise stated`). Such a table
# inherits that unit -- but ONLY when it prints no currency and no other
# quantity of its own. MEASURED on TCS, most unit-less note tables are not
# money in that unit at all: hedge notionals in foreign currency, promoters'
# share counts, revenue-by-geography percentages, subsidiaries' exchange
# rates. A wrong scale is a wrong number, so any doubt leaves `unknown`.

# How far back a note's heading may sit. A note runs to a few pages; with no
# heading in reach there is no note to inherit from.
_NOTE_LOOKBACK_CHARS: Final = 40_000
# A note heading on a line of its own: `14) Employee benefits`,
# `13. Other income`, `Note 21 - Leases`. Case-sensitive: a heading starts
# with a capital. A table row the OCR flattened onto one line can look like
# one; that only ends a note's block early, which inherits less, never more.
_NOTE_HEADING_RE: Final = re.compile(
    r"^[ \t]*(?:[Nn]ote[ \t]+)?\d{1,2}(?:\.\d{1,2})?[ \t]*[).:\-–]?[ \t]+[A-Z][^\n]{2,200}$",
    re.MULTILINE,
)
_GENERAL_RE: Final = re.compile(
    r"unless\s+otherwise\s+(?:stated|indicated|specified|mentioned|noted)", re.IGNORECASE)
# A declaration is a short line of its own. An amount in prose ("contribute
# ₹53 crore next year") names a unit but declares none.
_MAX_DECLARATION_CHARS: Final = 200
_DIGIT_RE: Final = re.compile(r"\d")
# A currency other than the rupee, in the table's header or caption: its
# amounts are not INR, whatever the note says.
_FOREIGN_RE: Final = re.compile(
    r"[$€£¥]|\b(?:USD|EUR|GBP|JPY|CHF|AUD|CAD|SGD|CNY|AED|HKD)\b|\bUS\s*dollars?\b"
    r"|\beuros?\b|\bpounds?\b|\byen\b|\bforeign\s+currenc|\breporting\s+currenc"
    r"|\bexchange\s+rates?\b|\bnotional\b",
    re.IGNORECASE,
)
# ... or printed beside the table: `(USD million)`, `(US$ in thousands)`.
_FOREIGN_UNIT_RE: Final = re.compile(
    r"[$€£¥]|\b(?:USD|EUR|GBP|JPY|CHF|AUD|CAD|SGD|CNY|AED|HKD)\b")
# A quantity that is not money in the note's unit: `%`, `No. of shares`.
_OTHER_QUANTITY_RE: Final = re.compile(r"%|\bno\.?\s+of\b|\bnumber\s+of\b", re.IGNORECASE)


def _header_text(table: Mapping[str, object]) -> str:
    """The table's caption and column-header cells (its first row when the OCR
    marked none), as one text."""
    parts: list[str] = []
    caption = table.get("caption")
    if isinstance(caption, Mapping) and isinstance(caption.get("content"), str):
        parts.append(str(caption["content"]))
    cells = table.get("cells")
    cells = [c for c in cells if isinstance(c, Mapping)] if isinstance(cells, list) else []
    header = [c for c in cells if c.get("kind") == "columnHeader"]
    if not header:
        header = [c for c in cells if c.get("row_index") == 0]
    parts.extend(str(c["content"]) for c in header if isinstance(c.get("content"), str))
    return "\n".join(parts)


def _prints_its_own_quantity(table: Mapping[str, object], window: str) -> bool:
    """True when the table shows any sign that a table-wide inherited rupee
    unit would be wrong for it: a foreign currency, a percentage or a count
    in its header or caption, a unit of its own per column, or a
    foreign-currency unit line beside it."""
    header = _header_text(table)
    return bool(
        _FOREIGN_RE.search(header) or _OTHER_QUANTITY_RE.search(header)
        or unit_from_text(header) is not None or _FOREIGN_UNIT_RE.search(window)
    )


def _declaration(line: str) -> ReportingUnit | None:
    """The unit a line declares, when it is a declaration and not an amount."""
    if len(line) > _MAX_DECLARATION_CHARS:
        return None
    got = unit_from_text(line)
    if got is None or _DIGIT_RE.search(got.printed):
        return None
    return got


def _note_unit(content: str, offset: int) -> ReportingUnit | None:
    """The unit the note holding the table at `offset` declared between its
    heading and the table, nearest the table; None when no note heading is in
    reach or the note declared none. A general declaration is not the note's
    own (see `_notes_declaration`)."""
    start = max(0, offset - _NOTE_LOOKBACK_CHARS)
    text = content[start:offset]
    headings = list(_NOTE_HEADING_RE.finditer(text))
    if not headings:
        return None
    found: ReportingUnit | None = None
    for raw in text[headings[-1].start():].splitlines():
        line = raw.strip()
        got = _declaration(line)
        if got is not None and not _GENERAL_RE.search(line):
            found = replace(got, printed=line, source=UNIT_FROM_NOTE_HEADING)
    return found


def _notes_declaration(content: str, offset: int) -> ReportingUnit | None:
    """The nearest general declaration before the table at `offset` --
    `(All amounts in ₹ crore, unless otherwise stated)` -- or None."""
    found: ReportingUnit | None = None
    for m in _GENERAL_RE.finditer(content, 0, offset):
        line_start = content.rfind("\n", 0, m.start()) + 1
        line_end = content.find("\n", m.end())
        line = content[line_start:line_end if line_end != -1 else len(content)].strip()
        got = _declaration(line)
        if got is not None:
            found = replace(got, printed=line, source=UNIT_FROM_NOTES_DECLARATION)
    return found


def note_table_unit(ocr: Mapping[str, object], table_index: int) -> ReportingUnit:
    """The unit a NOTE's table is printed in: what the table prints
    (`table_unit`) first; else, when it prints no currency or other quantity
    of its own, the unit its note declared under its heading; else the notes'
    general declaration. UNKNOWN otherwise. A statement face never inherits:
    every face prints its own unit. Total."""
    printed = table_unit(ocr, table_index)
    if printed.known:
        return printed
    tables = ocr.get("tables") if isinstance(ocr, Mapping) else None
    table = tables[table_index] if isinstance(tables, list) and (
        0 <= table_index < len(tables)) else None
    content = ocr.get("content") if isinstance(ocr, Mapping) else None
    if not isinstance(table, Mapping) or not isinstance(content, str):
        return UNKNOWN
    offset = _offset(table)
    if offset is None:
        return UNKNOWN
    window = content[max(0, offset - _LOOKBACK_CHARS):offset + _LOOKAHEAD_CHARS]
    if _prints_its_own_quantity(table, window):
        return UNKNOWN
    return _note_unit(content, offset) or _notes_declaration(content, offset) or UNKNOWN


def unit_for_kind(kind: str, statement_unit: ReportingUnit) -> ReportingUnit:
    """The unit a line of quantity `kind` (`fdi.shared.quantity`) is in, given
    its statement's printed unit. Per-share figures are rupees whatever the
    header says; counts and ratios are not money."""
    if kind == "per_share":
        return RUPEES
    if kind == "count":
        return NUMBER
    if kind == "ratio":
        return RATIO
    if kind == "currency":
        return statement_unit
    return UNKNOWN


def normalise(value: Decimal, unit: ReportingUnit) -> Decimal | None:
    """`value` in absolute units (rupees for INR), or None when the unit is
    unknown -- an unknown scale must never pass for a scale of one."""
    if not unit.known:
        return None
    return value * unit.scale


_MONTHS: Final = {
    m: i + 1 for i, m in enumerate(
        ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
    )
}
_DATE_RES: Final = (
    # March 31, 2026
    re.compile(r"(?P<mon>[A-Za-z]{3})[a-z]*\.?\s+(?P<day>\d{1,2}),?\s+(?P<year>(?:19|20)\d{2})"),
    # 31 March 2026 / 31st March, 2026
    re.compile(r"(?P<day>\d{1,2})(?:st|nd|rd|th)?\s+(?P<mon>[A-Za-z]{3})[a-z]*\.?,?\s+"
               r"(?P<year>(?:19|20)\d{2})"),
)


def _date_in(text: str) -> date | None:
    for pattern in _DATE_RES:
        m = pattern.search(text)
        if m is None:
            continue
        month = _MONTHS.get(m.group("mon").lower()[:3])
        if month is None:
            continue
        try:
            return date(int(m.group("year")), month, int(m.group("day")))
        except ValueError:
            continue
    return None


def column_period_ends(header: Sequence[str]) -> tuple[date, ...]:
    """The period-end dates a statement's column header prints, left to right
    (`Year ended March 31, 2026 | Year ended March 31, 2025`). Cells that print
    no date are skipped. Total."""
    out: list[date] = []
    for cell in header:
        if isinstance(cell, str):
            got = _date_in(cell)
            if got is not None:
                out.append(got)
    return tuple(out)
