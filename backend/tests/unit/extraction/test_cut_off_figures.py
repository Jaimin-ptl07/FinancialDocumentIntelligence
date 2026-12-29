"""A figure the model cut off at a separator is put back when a read is made
(ADR-0030). The first rows are the eight the live runs of 2026-12-29 stored."""

from __future__ import annotations

import pytest

from fdi.modules.extraction.domain.extractor import (
    Candidate,
    FieldSpec,
    UnitSpec,
    assemble_unit_results,
)
from fdi.modules.extraction.domain.schema.definitions import GroupDefinition
from fdi.modules.extraction.domain.schema.hashing import to_field_spec
from fdi.modules.extraction.domain.schema.parsing import field_from_mapping
from fdi.modules.extraction.domain.value_checks import (
    MODEL_VALUE,
    quotation_problems,
    whole_value,
)
from fdi.modules.extraction.models import FieldRead
from fdi.modules.extraction.services.views import (
    FieldColumn,
    ReportRow,
    ResultTable,
    ValueView,
    value_view,
)
from fdi.modules.research.tools.extraction import _values


def _whole(value: object, snippet: object, *, data_type: str = "decimal",
           label: str = "Retained earnings") -> object:
    return whole_value(value, snippet, data_type=data_type, label=label)


@pytest.mark.parametrize(("value", "snippet", "whole"), [
    # stored by the live runs
    (6, "| Foreign currency translation reserve | ... | 6,312 | 3,200 |", 6312),
    (94, "| Equity attributable to shareholders of the Company | 94,394 - | 94,394 - "
         "| 94 394 | ...", 94394),
    (49, "| Profit for the year | 49,210 | 48,553 |", 49210),
    (2, "| Other comprehensive income / (losses) | 2,711 | 571 |", 2711),
    (39, "| Dividend on equity shares | 39,437 | 44,864 |", 39437),
    (99, "| Retained earnings | ... | 99,883 | 88,777 |", 99883),
    # Indian grouping, cut at either separator
    (1, "| Sales | 1,23,456 | 98,765 |", 123456),
    (123, "| Sales | 1,23,456 | 98,765 |", 123456),
    # decimals survive
    (1, "| Sales | 1,234.56 | 998.10 |", 1234.56),
    # one sign on both sides
    (-5, "| Net foreign exchange gain / (loss) | (5,220) | 314 |", -5220),
    (-5, "| Net foreign exchange gain / (loss) | -5,220 | 314 |", -5220),
    # a note reference stands before the columns
    (4, "| Depreciation | 15 | 4,288 | 3,220 |", 4288),
    (4, "| Depreciation | 8(a) | 4,288 | 3,220 |", 4288),
    # an empty note cell: both columns follow it
    (4, "Depreciation |  | 4,288 | 3,220 |", 4288),
    # running text
    (4, "The charge was ₹4,288 crore (previous year: ₹3,220 crore).", 4288),
])
def test_a_cut_off_figure_is_put_back(value: object, snippet: str, whole: object) -> None:
    got = _whole(value, snippet)
    assert got == whole and type(got) is type(whole)
    assert quotation_problems(got, snippet) == []


@pytest.mark.parametrize(("value", "snippet"), [
    # two printed figures could be meant (the live runs' other two)
    (1, "| Non-controlling interests | 1,238 | 1,015 |"),
    (4, "Depreciation and amortisation expense |  | 4,288 | 4,220 |"),
    (94, "| Equity | 94,394 | 94 112 |"),  # one of them split by the OCR
    (4, "| Tax | (4,288) | 4,288 |"),  # or the same digits with two signs
    # not a cut: a wrong digit, another line, a decimal point, too many digits
    (84707, "Total Comprehensive Income for the Year | 84,207 | 78,873 |"),
    (69338, "Net Profit Attributable to Owners of the Company | 80,775 | 69,648 |"),
    (4.288, "| Depreciation | 4,288 | 3,220 |"),
    (42, "| Depreciation | 4,288 | 3,220 |"),
    (1234, "| Sales | 1,234.56 | 998.10 |"),
    # the sign is not certain
    (4, "| Tax | (4,288) | 3,220 |"),
    (-4, "| Tax | 4,288 | 3,220 |"),
    (4, "| Tax | - 4,288 | 3,220 |"),
    (4, "| Tax | 4,288) | 3,220 |"),
    (4, "| Tax | 4,288- | 3,220 |"),
    # the text gives the number itself, or something that makes it
    (4, "4 subsidiaries with revenue of ₹4,288 crore"),
    (4, "Four subsidiaries with revenue of ₹4,288 crore"),
    (10, "| Goodwill | 10(b) | 10,108 | 9,860 |"),
    (2, "| Movement | 2,711 | 5 | (3) |"),
    (4, "| Advance | 4,288 | 400 |"),
    (4, "| Advance | 4,000 | 3,220 |"),  # 4,000 million is 4 billion
    # the figure stands in the previous year's column
    (1, "| Exceptional items | 950 | 1,238 |"),
    (1, "| Exceptional items | - | 1,238 |"),
    (1, "| Exceptional items | | 1,238 |"),
    (1, "| Exceptional items | 24 | 1,238 |"),  # 24 may be this year's figure
    # a stray space may have split it
    (4, "Depreciation 9 4,288 | 3,220"),
    (12, "Depreciation 12,345 678 | 9,220"),
    # separators that group nothing
    (4, "refer notes 4,5 and 6"),
    (1, "| Sales | 1,23 | 998 |"),
    (0, "| Sales | 0,288 | 998 |"),
    # not numbers, or nothing quoted
    ("4", "| Depreciation | 4,288 | 3,220 |"),
    (True, "| Depreciation | 1,288 | 3,220 |"),
    (None, "| Depreciation | 4,288 | 3,220 |"),
    (float("nan"), "| Depreciation | 4,288 | 3,220 |"),
    ([4], "| Depreciation | 4,288 | 3,220 |"),
    (4, None),
    (4, ""),
    (4, "Depreciation"),
    # nothing to put back
    (4288, "| Depreciation | 4,288 | 3,220 |"),
])
def test_anything_less_certain_is_left_as_read(value: object, snippet: object) -> None:
    assert _whole(value, snippet) is None


def test_a_long_quotation_is_left_alone() -> None:
    rows = " | ".join(str(100 + 7 * i) for i in range(20))
    assert _whole(8, f"Assets | 8,888 | {rows} |") is None


@pytest.mark.parametrize(("value", "snippet", "whole"), [
    ({"current": 4, "prior": 3}, "| Tax | 4,288 | 3,220 |", {"current": 4288, "prior": 3220}),
    ({"current": 9108, "prior": 1}, "| Goodwill | 10(b) | 9,108 | 1,860 |",
     {"current": 9108, "prior": 1860}),
    ({"current": 4, "prior": None}, "| Tax | 4,288 | 3,220 |", {"current": 4288, "prior": None}),
    # each part takes its own column's figure or none
    ({"current": 4, "prior": 4}, "| Tax | 4,288 | 3,220 |", {"current": 4288, "prior": 4}),
    ({"current": 3, "prior": 4}, "| Tax | 4,288 | 3,220 |", None),
    ({"current": 4, "prior": 4}, "| Tax | 4,288 | 4,220 |", None),
    # which column is the previous year's?
    ({"current": 4288, "prior": 3}, "| Tax | 4,288 | 120 | 3,220 |", None),
    ({}, "| Tax | 4,288 | 3,220 |", None),
])
def test_the_two_years_of_a_value_are_judged_apart(
    value: dict[str, object], snippet: str, whole: object
) -> None:
    before = dict(value)
    assert _whole(value, snippet) == whole
    assert value == before


@pytest.mark.parametrize("label", [
    "Basic earnings per share", "Nominal Value Per Equity Share", "EPS (diluted)",
    "Debt equity ratio", "Effective tax rate", "Growth %", "Number of employees",
    "Debtor days", "Holding in the associate percent",
])
def test_a_field_whose_answers_are_small_is_left_alone(label: str) -> None:
    assert _whole(4, "| Line | 4,288 | 3,220 |", label=label) is None


@pytest.mark.parametrize("label", ["Rates and taxes", "Margin money deposits", "Share capital"])
def test_an_amount_whose_name_only_sounds_like_one_is_not(label: str) -> None:
    assert _whole(4, "| Line | 4,288 | 3,220 |", label=label) == 4288


def test_a_whole_number_field_takes_no_decimals() -> None:
    assert _whole(4, "| Shares | 4,288.50 | 3,220 |", data_type="integer") is None
    assert _whole(4, "| Shares | 4,288 | 3,220 |", data_type="integer") == 4288


# -- where it is applied -------------------------------------------------------

QUOTED = "| Retained earnings | 99,883 | 88,777 |"


def _record(answer: object, *, data_type: str = "decimal", unit: str | None = None
            ) -> dict[str, object]:
    field = FieldSpec(
        field_name="Retained earnings", data_type=data_type, retrieval_query="q", keywords=(),
        extraction_prompt="p", enum_values=None, module_id=1, module_name="Equity",
        unit_id="EQ", field_path="RE", unit=unit)
    unit_spec = UnitSpec("EQ", "Equity", "q", (), (field,))
    (record,) = assemble_unit_results(unit_spec, {"RE": answer},
                                      [Candidate("d:s", QUOTED, 7, 1.0, "hybrid")])
    return record


def test_the_model_s_own_number_is_kept_with_the_read() -> None:
    record = _record({"value": 99, "source": {"page": 7, "snippet": QUOTED}, "confidence": 0.9})
    assert (record["value"], record["confidence"], record["answered"]) == (99883, 0.9, True)
    assert record["source"][MODEL_VALUE] == 99  # type: ignore[index]
    assert record["source"]["snippet"] == QUOTED  # type: ignore[index]


@pytest.mark.parametrize("answer", [
    {"value": 99883, "source": {"snippet": QUOTED}},
    {"value": 88, "source": {"snippet": QUOTED}},
    # the model quoted nothing: the snippet is then the context's, not its own
    {"value": 99, "source": {"page": 7}},
    {"value": 99},
    {"value": None, "source": {"snippet": QUOTED}},
    None,
])
def test_an_answer_left_as_read_says_nothing_of_it(answer: object) -> None:
    record = _record(answer)
    assert record["value"] == (answer or {}).get("value")  # type: ignore[attr-defined]
    assert MODEL_VALUE not in record["source"]  # type: ignore[operator]


def test_the_field_decides_whether_it_applies() -> None:
    answer = {"value": 99, "source": {"snippet": QUOTED}}
    assert _record(answer, data_type="string")["value"] == 99
    assert _record(answer, unit="%")["value"] == 99
    assert _record(answer, unit="₹ crore")["value"] == 99883


def test_a_schema_field_hands_its_unit_to_the_engine() -> None:
    f = field_from_mapping({"name": "Coverage", "tag": "C", "data_type": "decimal",
                            "unit": "times"}, field_id="C")
    assert to_field_spec(f, GroupDefinition("g", "G", "q")).unit == "times"


def test_the_value_is_shown_as_extracted_beside_the_model_s_number() -> None:
    f = field_from_mapping({"name": "Retained earnings", "tag": "RE", "data_type": "decimal"},
                           field_id="RE")

    def shown(confidence: float) -> ValueView:
        read = FieldRead(id="r", doc_id="d", field_id="RE", status="extracted", value=99883,
                         confidence=confidence, basis="consolidated",
                         provenance={"snippet": QUOTED, MODEL_VALUE: 99})
        return value_view(f, read, None, 0.6)

    v = shown(0.9)
    assert (v.status, v.value, v.value_as_read, v.problems) == ("extracted", 99883, 99883, ())
    assert v.provenance[MODEL_VALUE] == 99
    assert shown(0.3).status == "needs_review"  # the other checks still judge it


def test_an_agent_is_told_too() -> None:
    def table(**provenance: object) -> ResultTable:
        v = ValueView(field_id="RE", status="extracted", value=99883, value_as_read=99883,
                      confidence=0.9, basis=None, read_id="r", provenance=provenance,
                      problems=(), review=None)
        return ResultTable("s", 1, (FieldColumn("RE", "Retained earnings", "RE", "extracted",
                                                "decimal", None),),
                           (ReportRow("d", "acme", "FY2025-26", None, (v,)),))

    (row,) = _values(table(page=7, **{MODEL_VALUE: 99}), None)
    assert row["values"][0][MODEL_VALUE] == 99  # type: ignore[index]
    (row,) = _values(table(page=7), None)
    assert MODEL_VALUE not in row["values"][0]  # type: ignore[index]
