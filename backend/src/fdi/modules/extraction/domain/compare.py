"""Compare two Extraction runs Field by Field, Report by Report (#87).

Pure: the service hands in each run's columns and cells; nothing here reads
the database. Used by `GET /extractions/compare` to judge a schema edit by
its effect -- typically vN against vN+1, or the draft against the latest
version, over the same filings.

**Matching Fields across runs.** A Field keeps its id across versions and
across forks (ADR-0004, ADR-0022), so Fields are paired by `field_id`
first. A Field that has no partner by id is then paired by `tag` -- the
standard schema's code for a Concept -- when that tag names exactly one
still-unpaired Field on each side (e.g. a Field deleted and re-added under
the same tag). Anything left is present in one run only: its cells compare
against "nothing", so a Field added in B with values shows as newly found
and a Field removed in B as lost.

**Classifying a cell.** A cell *has a value* when its status is a read or
computed value (not `failed`, `not_found` or `not_extracted`) and the value
is not empty (a two-period value needs at least one period):

* `changed`   -- both runs have a value and they differ;
* `new`       -- only run B has a value;
* `lost`      -- only run A has a value;
* `unchanged` -- both have the same value, or neither has one.

Numbers are equal within a relative tolerance of 1e-9 (a value read twice as
`1000` and `1000.0` is not a change); strings compare after trimming; a
two-period value compares period by period.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final, Literal

Change = Literal["changed", "new", "lost", "unchanged"]
CHANGES: Final[tuple[Change, ...]] = ("changed", "new", "lost", "unchanged")
_NO_VALUE: Final = frozenset({"failed", "not_found", "not_extracted"})


@dataclass(frozen=True)
class CompareField:
    field_id: str
    name: str
    tag: str | None


@dataclass(frozen=True)
class CompareCell:
    value: object
    status: str


@dataclass(frozen=True)
class FieldPair:
    a: CompareField | None
    b: CompareField | None
    matched_by: Literal["field_id", "tag"] | None


def _is_empty(value: object) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip() == ""
    if isinstance(value, Mapping):
        return all(_is_empty(v) for v in value.values())
    return False


def has_value(cell: CompareCell | None) -> bool:
    return cell is not None and cell.status not in _NO_VALUE and not _is_empty(cell.value)


def _number(v: object) -> float | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, int | float):
        return float(v)
    return None


def same_value(x: object, y: object) -> bool:
    if isinstance(x, bool) or isinstance(y, bool):
        return isinstance(x, bool) and isinstance(y, bool) and x == y
    nx, ny = _number(x), _number(y)
    if nx is not None and ny is not None:
        return math.isclose(nx, ny, rel_tol=1e-9, abs_tol=1e-9)
    if isinstance(x, str) and isinstance(y, str):
        return x.strip() == y.strip()
    if isinstance(x, Mapping) and isinstance(y, Mapping):
        keys = set(x) | set(y)
        return all(same_value(x.get(k), y.get(k)) for k in keys)
    if isinstance(x, Mapping) or isinstance(y, Mapping):
        # A scalar is the current period of a two-period value.
        cx = x.get("current") if isinstance(x, Mapping) else x
        cy = y.get("current") if isinstance(y, Mapping) else y
        other = x if isinstance(x, Mapping) else y
        assert isinstance(other, Mapping)
        rest_empty = all(_is_empty(v) for k, v in other.items() if k != "current")
        return rest_empty and same_value(cx, cy)
    return x == y


def classify(a: CompareCell | None, b: CompareCell | None) -> Change:
    in_a, in_b = has_value(a), has_value(b)
    if in_a and in_b:
        assert a is not None and b is not None
        return "unchanged" if same_value(a.value, b.value) else "changed"
    if in_b:
        return "new"
    if in_a:
        return "lost"
    return "unchanged"


def match_fields(a: Sequence[CompareField], b: Sequence[CompareField]) -> list[FieldPair]:
    """Pairs in B's order, then A's Fields that B no longer has. See the
    module docstring for the rule."""
    a_by_id = {f.field_id: f for f in a}
    paired_a: set[str] = set()
    pairs: list[FieldPair | None] = []
    unpaired_b: list[int] = []
    for i, f in enumerate(b):
        partner = a_by_id.get(f.field_id)
        if partner is not None:
            pairs.append(FieldPair(partner, f, "field_id"))
            paired_a.add(partner.field_id)
        else:
            pairs.append(None)
            unpaired_b.append(i)

    def by_tag(fields: Sequence[CompareField]) -> dict[str, list[CompareField]]:
        out: dict[str, list[CompareField]] = {}
        for f in fields:
            if f.tag:
                out.setdefault(f.tag, []).append(f)
        return out

    rest_a = by_tag([f for f in a if f.field_id not in paired_a])
    rest_b = by_tag([b[i] for i in unpaired_b])
    for i in unpaired_b:
        f = b[i]
        candidates = rest_a.get(f.tag or "", [])
        if f.tag and len(candidates) == 1 and len(rest_b.get(f.tag, [])) == 1:
            pairs[i] = FieldPair(candidates[0], f, "tag")
            paired_a.add(candidates[0].field_id)
        else:
            pairs[i] = FieldPair(None, f, None)
    out = [p for p in pairs if p is not None]
    out.extend(FieldPair(f, None, None) for f in a if f.field_id not in paired_a)
    return out
