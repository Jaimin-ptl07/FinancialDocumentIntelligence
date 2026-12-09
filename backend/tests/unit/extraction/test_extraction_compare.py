"""`fdi.modules.extraction.domain.compare` -- how two runs' Fields are paired and how
each cell is classified (#87, ADR-0023)."""

from fdi.modules.extraction.domain.compare import (
    CompareCell,
    CompareField,
    classify,
    has_value,
    match_fields,
    same_value,
)


def f(field_id: str, tag: str | None = None, name: str | None = None) -> CompareField:
    return CompareField(field_id, name or field_id, tag)


def cell(value: object, status: str = "extracted") -> CompareCell:
    return CompareCell(value, status)


def test_fields_pair_by_id_first_in_b_order_then_a_only_fields() -> None:
    a = [f("rev", "REV"), f("oi", "OI"), f("gone", "GONE")]
    b = [f("oi", "OI", name="Other income (renamed)"), f("rev", "REV"), f("capex", "CAPEX")]
    pairs = match_fields(a, b)
    assert [(p.a.field_id if p.a else None, p.b.field_id if p.b else None, p.matched_by)
            for p in pairs] == [
        ("oi", "oi", "field_id"), ("rev", "rev", "field_id"), (None, "capex", None),
        ("gone", None, None),
    ]


def test_an_unpaired_field_falls_back_to_a_unique_tag() -> None:
    # Revenue was deleted and re-added: a new id, the same tag.
    pairs = match_fields([f("rev-old", "REV")], [f("rev-new", "REV")])
    assert len(pairs) == 1
    assert (pairs[0].a, pairs[0].b, pairs[0].matched_by) == (
        f("rev-old", "REV"), f("rev-new", "REV"), "tag")


def test_an_ambiguous_tag_does_not_pair() -> None:
    pairs = match_fields([f("a1", "REV")], [f("b1", "REV"), f("b2", "REV")])
    assert all(p.matched_by is None for p in pairs)
    assert len(pairs) == 3


def test_an_id_match_wins_over_a_tag_match() -> None:
    # b's "x" carries a's tag, but "rev" pairs by id: tags never steal.
    pairs = match_fields([f("rev", "REV")], [f("x", "REV"), f("rev", "REV")])
    by_b = {p.b.field_id: p for p in pairs if p.b}
    assert by_b["rev"].matched_by == "field_id"
    assert by_b["x"].a is None


def test_classification() -> None:
    assert classify(cell(100.0), cell(100)) == "unchanged"
    assert classify(cell(100.0), cell(101.0)) == "changed"
    assert classify(None, cell(5.0)) == "new"
    assert classify(cell(None, "not_found"), cell(5.0)) == "new"
    assert classify(cell(5.0), cell(None, "failed")) == "lost"
    assert classify(cell(5.0), None) == "lost"
    assert classify(cell(None, "not_found"), cell(None, "not_extracted")) == "unchanged"
    assert classify(None, None) == "unchanged"


def test_a_failed_or_empty_read_has_no_value() -> None:
    assert not has_value(cell(3.0, "failed"))
    assert not has_value(cell("  ", "extracted"))
    assert not has_value(cell({"current": None, "prior": None}))
    assert has_value(cell({"current": None, "prior": 4.0}))
    assert has_value(cell(0, "derived"))


def test_value_equality() -> None:
    assert same_value(1000, 1000.0)
    assert same_value(0.1 + 0.2, 0.3)
    assert not same_value(True, 1)
    assert same_value(" Deloitte ", "Deloitte")
    assert same_value({"current": 5.0, "prior": 4.0}, {"current": 5, "prior": 4})
    assert not same_value({"current": 5.0, "prior": 4.0}, {"current": 5.0, "prior": 3.0})
    assert same_value(5.0, {"current": 5.0, "prior": None})
    assert not same_value(5.0, {"current": 5.0, "prior": 4.0})
