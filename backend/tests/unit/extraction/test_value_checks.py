"""Does an Extracted value agree with the text it was quoted from, and with
the Report's other Fields (#190)? The rows are the ones the four live runs of
2026-12-29 stored: every kind of mismatch found among their 171 values."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from fdi.modules.extraction.domain.schema.parsing import field_from_mapping
from fdi.modules.extraction.domain.value_checks import current_tax_problem, quotation_problems
from fdi.modules.extraction.models import FieldRead, ValueReview
from fdi.modules.extraction.services.views import ValueView, value_view, with_tax_check


@pytest.mark.parametrize(("value", "snippet"), [
    # a misread digit (RIL PBMI, the reported case)
    (84707, "Total Comprehensive Income for the Year | 84,207 | 78,873 |"),
    # another line quoted than the one the value would be on (RIL TOTCIR)
    (69338, "Net Profit Attributable to Owners of the Company | 80,775 | 69,648 |"),
    # only the digits before a separator
    (4, "Depreciation and amortisation expense |  | 4,288 | 4,220 |"),
    (1, "| Non-controlling interests | 1,238 | 1,015 |"),
    (6, "| Foreign currency translation reserve | ... | 6,312 | 3,200 |"),
    (94, "| Equity attributable to shareholders | 94,394 - | 94,394 - | 94 394 | ...'"),
    (99, "| Retained earnings | ... | 99,883 | 88,777 |"),
    # a separator read as a decimal point: never taken for a change of unit
    (1.833, "Other financial assets | 8(f) | 1,833 | 2,742 |"),
    # a note reference is not a figure
    (10, "| Goodwill | 10(b) | 9,108 | 1,860 |"),
    # one period of two
    ({"current": 9108, "prior": 1}, "| Goodwill | 10(b) | 9,108 | 1,860 |"),
])
def test_a_value_its_quoted_text_does_not_print_is_a_problem(
    value: object, snippet: str
) -> None:
    assert len(quotation_problems(value, snippet)) == 1


@pytest.mark.parametrize(("value", "snippet"), [
    (1043589, "| Value of Sales | 10,43,589 | 9,60,355 |"),
    (5560.0, "Depreciation |  | 5,560 | 5,242"),
    (24.0, "| Rental Income | 24.00 | 16.00 |"),
    (10.0, "Face value per equity share | ₹10/- | ₹10/- |"),
    (500, "Rs.500 per share, previously Rs.400"),
    # signs and brackets
    (-522, "| Net foreign exchange gain / (loss) | (522) | 314 |"),
    (522, "| Net foreign exchange loss | (522) | 314 |"),
    # a digit group the OCR separated with a space
    (9453, "Lease liabilities |  | 9 453 | 7,838 |"),
    (14178, "Current tax 15 14,178 14,823"),
    (230, "Rent 15 230 240"),
    # a printed nil
    (0, "contribution to an electoral trust of NIL and ₹218 crore for the year"),
    (0.0, "Other Comprehensive Income | - | - | Total (Net of Tax) | - | - |"),
    # a total of the quoted lines
    (1859, "expensed ₹270 crore and ₹291 crore for 2026 and 2025\n"
           "expensed ₹1,589 crore and ₹1,458 crore for 2026 and 2025"),
    (4067, "Exceptional items | | | Re-structuring | 21 | 929 | - | Labour Codes | 22 | 2,128 "
           "| - | Legal claim | 19 | 1,010 | -"),
    (201, "not reclassified | | (69) | 45 | ... | reclassified | | 270 | (146)"),
    (-1031, "equity shares | 35 | (24) |\nother than equity shares | (1,066) | 593 |"),
    # units and rounding
    (56.13, "₹5,613 lakh towards advertisement and ₹4,722 lakh a year before"),
    (59.7, "Basic Earnings Per Share (₹) | 59.69 | 51.47 |"),
    ({"current": 9108, "prior": None}, "| Goodwill | 10(b) | 9,108 | 1,860 |"),
    ({"current": 9108, "prior": 1860}, "| Goodwill | 10(b) | 9,108 | 1,860 |"),
])
def test_a_value_the_quoted_text_supports_is_not(value: object, snippet: str) -> None:
    assert quotation_problems(value, snippet) == []


@pytest.mark.parametrize("snippet", [None, "", 7, "three subsidiaries", "| Particulars | | |"])
def test_text_without_a_figure_contradicts_nothing(snippet: object) -> None:
    assert quotation_problems(3, snippet) == []


@pytest.mark.parametrize("value", [None, True, "84,207", float("nan"), float("inf"), [1], {}])
def test_only_numbers_are_compared(value: object) -> None:
    assert quotation_problems(value, "Total | 1,234 |") == []


def test_a_long_quotation_is_not_judged_by_what_its_lines_may_add_up_to() -> None:
    rows = " | ".join(str(1000 + 7 * i) for i in range(40))
    assert quotation_problems(2, rows) == []
    assert quotation_problems(1, f"{rows} | 1,238 |") != []  # still a cut-off number


def test_the_problem_names_what_was_printed() -> None:
    (problem,) = quotation_problems(1184707, "Total | 11,84,207 | (78,873) |")
    assert problem == "1184707 is not in the quoted text, which prints 11,84,207, (78,873)"
    (problem,) = quotation_problems(94, "Equity | 94,394 - | 94,394 - | 94 394 |")
    assert problem == "94 is not in the quoted text, which prints 94 394, 94,394"


def test_a_net_tax_taken_from_a_note_is_a_problem() -> None:
    # REMC FY2024-25: the statement prints current tax 2,681.75 and deferred
    # tax 450.34; the note on page 82 gives their net, 2,231.41.
    figures = {"PBTR": 10162.5, "CT": 2231.41, "DT": 450.34, "PATR": 7931.09}
    assert "450.34" in (current_tax_problem(figures) or "")
    assert current_tax_problem({**figures, "CT": -2231.41, "DT": -450.34})
    assert current_tax_problem({**figures, "CT": 2681.75}) is None
    assert current_tax_problem({**figures, "CT": -2681.75}) is None


@pytest.mark.parametrize("figures", [
    {"PBTR": 123162, "CT": 9736, "DT": 17816, "PATR": 95610},     # RIL
    {"PBTR": 65487, "CT": 16388, "DT": -355, "PATR": 49454},      # TCS consolidated
    {"PBTR": 62806, "CT": 14178, "DT": -468, "PATR": 49096},      # TCS standalone
    {"PBTR": 100, "CT": 25, "DT": 0, "PATR": 75},                 # no deferred tax
    {"PBTR": 100, "CT": 25, "DT": 1, "PATR": 75},                 # rounding, not a contradiction
    {"PBTR": 100, "CT": 25, "PATR": 75},
    {"PBTR": 100, "CT": 25, "DT": None, "PATR": 75},
    {"PBTR": 100, "CT": "25", "DT": 5, "PATR": 75},
])
def test_correct_tax_lines_are_not(figures: dict[str, object]) -> None:
    assert current_tax_problem(figures) is None


# -- what an Invitee sees ----------------------------------------------------


def _field(tag: str = "PBMI", **raw: object):
    return field_from_mapping({"name": tag, "tag": tag, "data_type": "decimal", **raw},
                              field_id=tag)


def _read(value: object, snippet: str, tag: str = "PBMI") -> FieldRead:
    return FieldRead(id=f"r-{tag}", doc_id="d", field_id=tag, status="extracted", value=value,
                     confidence=1.0, basis="consolidated", provenance={"snippet": snippet})


def _review(action: str, value: object = None) -> ValueReview:
    return ValueReview(id="v", read_id="r", action=action, value=value, note="", user_id="u",
                       created_at=datetime.now(UTC))


MISREAD = "Total Comprehensive Income for the Year | 84,207 | 78,873 |"


def test_a_misread_value_is_kept_as_read_and_needs_review() -> None:
    v = value_view(_field(), _read(84707, MISREAD), None, 0.6)
    assert (v.status, v.value, v.value_as_read) == ("needs_review", 84707, 84707)
    assert "84,207" in v.problems[0]
    assert value_view(_field(), _read(84207, MISREAD), None, 0.6).status == "extracted"


def test_a_review_settles_it() -> None:
    v = value_view(_field(), _read(84707, MISREAD), _review("corrected", 84207), 0.6)
    assert (v.status, v.value) == ("corrected", 84207)


def test_only_numeric_fields_are_compared_with_their_quotation() -> None:
    text = _field(data_type="string")
    assert value_view(text, _read("FY26", "for 2025", ), None, 0.6).status == "extracted"


def _tax_values(**reviews: ValueReview) -> tuple[list[object], dict[str, ValueView]]:
    figures = {"PBTR": 10162.5, "CT": 2231.41, "DT": 450.34, "PATR": 7931.09}
    fields = [_field(t) for t in figures]
    return fields, {f.field_id: value_view(f, _read(figures[f.field_id], "", f.field_id),
                                           reviews.get(f.field_id), 0.6) for f in fields}


def test_a_net_current_tax_needs_review_and_nothing_else_changes() -> None:
    fields, values = _tax_values()
    out = with_tax_check(fields, values)
    assert out["CT"].status == "needs_review" and out["CT"].value == 2231.41
    assert len(out["CT"].problems) == 1
    assert {k: v for k, v in out.items() if k != "CT"} == {
        k: v for k, v in values.items() if k != "CT"}


def test_the_tax_check_uses_what_an_invitee_decided() -> None:
    fields, values = _tax_values(CT=_review("accepted"))
    assert with_tax_check(fields, values)["CT"].status == "accepted"
    fields, values = _tax_values(DT=_review("rejected"))
    assert with_tax_check(fields, values)["CT"].status == "extracted"
