"""Reading the unit a statement is printed in, and exact decimals from
printed cells (S5)."""

from datetime import date
from decimal import Decimal

import pytest

from fdi.shared.numbers import parse_amount, parse_decimal, printed_places
from fdi.shared.reporting_unit import (
    NUMBER,
    RATIO,
    RUPEES,
    UNIT_FROM_LINE_KIND,
    UNIT_FROM_NOTE_HEADING,
    UNIT_FROM_NOTES_DECLARATION,
    UNIT_FROM_NOWHERE,
    UNIT_FROM_TABLE,
    UNKNOWN,
    column_period_ends,
    normalise,
    note_table_unit,
    table_unit,
    unit_for_kind,
    unit_from_text,
)


@pytest.mark.parametrize(
    ("text", "label", "scale"),
    [
        ("(₹ crore)", "INR crore", "10000000"),
        ("(₹ crores)", "INR crore", "10000000"),
        ("(₹ in lakhs)", "INR lakh", "100000"),
        ("(Rs. in Lakhs)", "INR lakh", "100000"),
        ("(All amounts in ₹ crore, unless otherwise stated)", "INR crore", "10000000"),
        ("INR million", "INR million", "1000000"),
        ("Amounts in crores of rupees", "INR crore", "10000000"),
        ("(₹)", "INR", "1"),
    ],
)
def test_unit_declarations(text: str, label: str, scale: str) -> None:
    got = unit_from_text(text)
    assert got is not None
    assert (got.label, got.scale, got.currency) == (label, Decimal(scale), "INR")


def test_text_with_no_unit_declares_none() -> None:
    assert unit_from_text("Revenue from operations") is None
    assert unit_from_text("crore") is None          # a scale with no currency
    assert unit_from_text(None) is None


def test_the_unit_nearest_the_table_wins_even_when_the_span_splits_it() -> None:
    # MEASURED on TCS FY2024-25: Azure DI's table span began inside the
    # unit line, splitting `(₹ c|rore)` across the boundary.
    before = "Balance Sheet (₹ in lakhs)\n...\nStatement of Profit and Loss\n(₹ c"
    content = before + "rore)\nNote\nYear ended March 31, 2025\nRevenue 1,000"
    ocr = {"content": content, "tables": [{"spans": [{"offset": len(before), "length": 50}]}]}
    assert table_unit(ocr, 0).label == "INR crore"


def test_a_table_caption_wins_and_no_declaration_is_unknown() -> None:
    ocr = {"content": "nothing here", "tables": [
        {"caption": {"content": "Other income (₹ in lakhs)"}, "spans": [{"offset": 0}]},
        {"spans": [{"offset": 5, "length": 3}]},
    ]}
    assert table_unit(ocr, 0).label == "INR lakh"
    assert table_unit(ocr, 1) == UNKNOWN
    assert table_unit(ocr, 7) == UNKNOWN
    assert table_unit({}, 0) == UNKNOWN


def test_a_lines_kind_decides_its_unit() -> None:
    crore = unit_from_text("(₹ crore)")
    assert crore is not None
    assert unit_for_kind("currency", crore) == crore
    assert unit_for_kind("per_share", crore) == RUPEES
    assert unit_for_kind("count", crore) == NUMBER
    assert unit_for_kind("ratio", crore) == RATIO
    assert unit_for_kind("unknown", crore) == UNKNOWN


def test_normalise_refuses_an_unknown_scale() -> None:
    crore = unit_from_text("(₹ crore)")
    assert crore is not None
    assert normalise(Decimal("2.5"), crore) == Decimal("25000000.0")
    assert normalise(Decimal("2.5"), UNKNOWN) is None


def test_the_printed_unit_text_is_not_part_of_a_units_identity() -> None:
    assert unit_from_text("(₹ crore)") == unit_from_text("(₹ crores)")


def test_column_period_ends() -> None:
    assert column_period_ends(
        ["", "Note", "Year ended March 31, 2026", "Year ended March 31, 2025"]
    ) == (date(2026, 3, 31), date(2025, 3, 31))
    assert column_period_ends(["As at 31 March 2026", "As at 31st March, 2025"]) == (
        date(2026, 3, 31), date(2025, 3, 31))
    assert column_period_ends(["Particulars", "Note"]) == ()


@pytest.mark.parametrize(
    ("text", "value", "places"),
    [
        ("2,67,021", "267021", 0),
        ("14,372.80", "14372.80", 2),
        ("(2,681.75)", "-2681.75", 2),
        ("₹ 1,10,270 Cr", "110270", 0),
        ("−468", "-468", 0),
    ],
)
def test_parse_decimal_is_exact_and_keeps_printed_places(
    text: str, value: str, places: int
) -> None:
    got = parse_decimal(text)
    assert got == Decimal(value)
    assert got is not None and printed_places(got) == places
    assert float(got) == parse_amount(text)        # one grammar, two types


@pytest.mark.parametrize("text", ["-", "", "NIL", "Revenue", None, 12.5, "1/2"])
def test_parse_decimal_rejects_what_is_not_an_amount(text: object) -> None:
    assert parse_decimal(text) is None


# -- a note table with no unit line of its own (#68) ---------------------------
#
# MEASURED on TCS: a note's later tables sit mid-page with no `(₹ crore)` of
# their own; the note printed it once, above its first table. Such a table
# inherits the unit the note itself declared, or the notes' general declaration
# ("All amounts in ₹ crore, unless otherwise stated") -- but only when it prints
# no currency or other quantity of its own.

_PROSE = "The Group operates defined benefit plans as set out below. " * 15  # > lookback


def _note_ocr(
    before: str, *, header: tuple[str, ...] = ("", "As at March 31, 2026", "As at March 31, 2025"),
    caption: str | None = None,
) -> dict[str, object]:
    """One table, its header row `header`, after the page text `before`."""
    table: dict[str, object] = {
        "spans": [{"offset": len(before), "length": 40}],
        "cells": [{"row_index": 0, "column_index": c, "kind": "columnHeader", "content": h}
                  for c, h in enumerate(header)]
        + [{"row_index": 1, "column_index": 0, "content": "Service cost"},
           {"row_index": 1, "column_index": 1, "content": "540"},
           {"row_index": 1, "column_index": 2, "content": "32"}],
    }
    if caption is not None:
        table["caption"] = {"content": caption}
    return {"content": before + "Service cost\n540\n32\n", "tables": [table]}


NOTE_HEADING = "14) Employee benefits\n(₹ crore)\nFirst table of the note\n1,000\n" + _PROSE
DECLARATION = ("Notes forming part of the Consolidated Financial Statements\n"
               "(All amounts in ₹ lakhs, unless otherwise stated)\n"
               "13) Other income\nOther income is recognised when earned. " + _PROSE)


def test_a_printed_unit_wins_over_anything_it_could_inherit() -> None:
    # The notes declare lakh, the note crore, and the table itself million.
    ocr = _note_ocr(DECLARATION + NOTE_HEADING + "\n(₹ million)\n")
    got = note_table_unit(ocr, 0)
    assert (got.label, got.source, got.printed) == ("INR million", UNIT_FROM_TABLE, "₹ million")
    assert table_unit(ocr, 0).source == UNIT_FROM_TABLE


def test_a_note_table_inherits_the_unit_its_own_note_declared() -> None:
    ocr = _note_ocr(NOTE_HEADING)
    assert table_unit(ocr, 0) == UNKNOWN          # nothing printed at the table
    got = note_table_unit(ocr, 0)
    assert (got.label, got.scale, got.source) == ("INR crore", Decimal("10000000"),
                                                  UNIT_FROM_NOTE_HEADING)
    assert got.printed == "(₹ crore)"


def test_a_note_table_inherits_the_notes_general_declaration() -> None:
    got = note_table_unit(_note_ocr(DECLARATION), 0)
    assert (got.label, got.source) == ("INR lakh", UNIT_FROM_NOTES_DECLARATION)
    assert "unless otherwise stated" in got.printed


def test_the_notes_own_unit_wins_over_the_general_declaration() -> None:
    got = note_table_unit(_note_ocr(DECLARATION + NOTE_HEADING), 0)
    assert (got.label, got.source) == ("INR crore", UNIT_FROM_NOTE_HEADING)


@pytest.mark.parametrize(
    ("header", "caption", "unit_line"),
    [
        (("Foreign currency", "Notional amount of contracts (In million)"), None, ""),
        (("", "Notional (USD million)", "Notional (USD million)"), None, ""),
        (("", "As at March 31, 2026 $", "As at March 31, 2025 $"), None, ""),
        (("", "EUR", "GBP"), None, ""),
        (("Currency", "2026", "2025"), "Hedges outstanding, in US Dollar", ""),
        (("", "2026", "2025"), None, "(USD million)\n"),
        (("", "2026", "2025"), None, "(US$ in thousands)\n"),
        (("Reporting Currency", "Exchange Rate", "Share Capital"), None, ""),
    ],
)
def test_a_foreign_currency_table_is_never_given_inr(
    header: tuple[str, ...], caption: str | None, unit_line: str
) -> None:
    for before in (NOTE_HEADING, DECLARATION, DECLARATION + NOTE_HEADING):
        ocr = _note_ocr(before + unit_line, header=header, caption=caption)
        assert note_table_unit(ocr, 0) == UNKNOWN, (header, caption, unit_line)


@pytest.mark.parametrize(
    "header",
    [
        ("Promoter name", "No. of shares", "% of total shares"),
        ("", "Gross%", "Net%"),
        ("Name of the entity", "As % of consolidated net assets", "Amount (₹ crore)"),
        ("", "Number of options", "Weighted average exercise price"),
    ],
)
def test_a_table_printing_other_quantities_inherits_nothing(header: tuple[str, ...]) -> None:
    # MEASURED on TCS: a promoters' shareholding (share counts), revenue by
    # geography (percentages) and the subsidiaries' share of net assets (a %
    # column beside each amount) -- the graph reads the count or the %, so a
    # table-wide ₹ crore would be wrong.
    assert note_table_unit(_note_ocr(NOTE_HEADING, header=header), 0) == UNKNOWN


def test_nothing_to_inherit_stays_unknown() -> None:
    assert note_table_unit(_note_ocr("18) Earnings per share\n" + _PROSE), 0) == UNKNOWN
    assert note_table_unit(_note_ocr(_PROSE), 0) == UNKNOWN
    assert note_table_unit({}, 0) == UNKNOWN
    assert note_table_unit({"content": NOTE_HEADING, "tables": [{}]}, 0) == UNKNOWN


def test_a_unit_declared_by_an_earlier_note_is_not_inherited() -> None:
    before = NOTE_HEADING + "\n15) Earnings per share\n" + _PROSE
    assert note_table_unit(_note_ocr(before), 0) == UNKNOWN


def test_an_amount_in_prose_is_not_a_declaration() -> None:
    before = ("14) Employee benefits\nThe Group expects to contribute ₹53 crore to its "
              "funds next year.\n" + _PROSE)
    assert note_table_unit(_note_ocr(before), 0) == UNKNOWN


def test_a_lines_kind_keeps_the_unit_source() -> None:
    inherited = note_table_unit(_note_ocr(NOTE_HEADING), 0)
    assert unit_for_kind("currency", inherited).source == UNIT_FROM_NOTE_HEADING
    assert unit_for_kind("per_share", inherited).source == UNIT_FROM_LINE_KIND
    assert UNKNOWN.source == UNIT_FROM_NOWHERE
