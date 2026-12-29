"""How a retrieval group's Fields are split into model calls (#184)."""

import json
from dataclasses import replace
from pathlib import Path

import pytest

from fdi.modules.extraction.domain.batches import (
    DEFAULT_CALL_LIMITS,
    CallLimits,
    call_bounds,
    formula_paths,
    split_fields,
)
from fdi.modules.extraction.domain.extractor import FieldSpec, group_fields_by_unit
from fdi.modules.extraction.domain.schema.hashing import to_field_spec
from fdi.modules.extraction.domain.schema.standard import compile_standard_schema

ROOT = Path(__file__).resolve().parents[4]
STANDARD = compile_standard_schema(json.loads(
    (ROOT / "docs/architecture/field-extraction-schema.v4_3.json").read_text(encoding="utf-8")))


def _specs(groups: set[str]) -> list[FieldSpec]:
    by_key = {g.key: g for g in STANDARD.groups}
    paths = formula_paths(STANDARD.fields)
    return [replace(to_field_spec(f, by_key[str(f.group)]), formula_path=paths[f.field_id])
            for f in STANDARD.fields if f.group in groups and f.origin != "derived"]


def _plain(n: int) -> list[FieldSpec]:
    return [FieldSpec(field_name=f"f{i}", data_type="decimal", retrieval_query="q", keywords=(),
                      extraction_prompt="p", enum_values=None, module_id=1, module_name="M",
                      unit_id="U", field_path=f"F{i}") for i in range(n)]


@pytest.mark.parametrize(("n", "cap", "sizes"), [
    (0, 3, []), (3, 3, [3]), (4, 3, [2, 2]), (7, 3, [2, 2, 3]), (5, 1, [1] * 5)])
def test_fields_with_no_formulas_are_split_evenly(n, cap, sizes):
    fields = _plain(n)
    parts = split_fields(fields, cap)
    assert [len(p) for p in parts] == sizes
    assert [f for p in parts for f in p] == fields


@pytest.mark.parametrize("cap", [20, 40, 65, 97, 110])
def test_every_split_of_the_standard_groups_is_complete_ordered_and_capped(cap):
    for unit in group_fields_by_unit(_specs({g.key for g in STANDARD.groups})):
        parts = split_fields(unit.fields, cap)
        assert tuple(f for p in parts for f in p) == unit.fields
        assert len(parts) == -(-len(unit.fields) // cap)
        assert max(map(len, parts)) <= cap


def test_by_default_only_profit_and_loss_is_split():
    sizes = {u.unit_id: len(split_fields(u.fields, DEFAULT_CALL_LIMITS.max_fields_per_call))
             for u in group_fields_by_unit(_specs({g.key for g in STANDARD.groups}))}
    assert sorted(sizes.values()) == [1, 1, 1, 1, 2]


def test_a_cut_keeps_the_inputs_of_one_formula_together():
    fields = [replace(f, formula_path=("A",) if i < 4 else ("B",))
              for i, f in enumerate(_plain(6))]
    assert [len(p) for p in split_fields(fields, 5)] == [4, 2]
    nested = [replace(f, formula_path=("T", "A") if i < 4 else ("T", "B"))
              for i, f in enumerate(_plain(6))]
    assert [len(p) for p in split_fields(nested, 5)] == [4, 2]


def test_no_inner_formula_of_profit_and_loss_is_cut():
    first, second = split_fields(_specs({"PL"}), 110)
    inner = {f.formula_path[-1] for f in first if len(f.formula_path) > 1}
    assert not inner & {f.formula_path[-1] for f in second if len(f.formula_path) > 1}


def test_formula_paths_run_from_the_outermost_total():
    by_tag = {f.tag: f.field_id for f in STANDARD.fields}
    paths = formula_paths(STANDARD.fields)
    assert paths[by_tag["NLFA"]] == ("TOTOTEXP", "WOANL")
    assert paths[by_tag["PBTR"]] == ()


def test_call_bounds_count_every_group_and_every_follow_up():
    limits = CallLimits(max_fields_per_call=3, follow_up_rounds=2)
    other = [replace(f, unit_id="V") for f in _plain(2)]
    assert call_bounds([*_plain(4), *other], limits) == (3, 9)
    assert call_bounds([], limits) == (0, 0)


@pytest.mark.parametrize("bad", [{"max_fields_per_call": 0}, {"follow_up_rounds": -1}])
def test_limits_that_could_never_finish_are_refused(bad):
    with pytest.raises(ValueError):
        CallLimits(**bad)
