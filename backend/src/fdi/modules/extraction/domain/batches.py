"""How many model calls a retrieval group takes, and which Fields go in each
(#184).

JSON mode guarantees valid JSON, not that every requested key is in it: asked
for the 194 Profit and Loss Fields at once, the model ended three replies of
four after 5 to 36 of them. So one call carries at most `max_fields_per_call`
Fields, and the Fields a reply leaves out are asked for again, over the same
context, at most `follow_up_rounds` times.

A split never changes what is read, only which call reads it: the group is
retrieved once, every call gets the whole context, and a Field's cache key
(`fdi.modules.extraction.domain.plan.cache_key`) knows nothing of its call.

Pure (`domain` law): no I/O, deterministic.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from fdi.modules.extraction.domain.extractor import FieldSpec, group_fields_by_unit
from fdi.modules.extraction.domain.schema.definitions import FieldDefinition


@dataclass(frozen=True)
class CallLimits:
    """`max_fields_per_call` 110: just above the largest group seen answered
    in full (108, once), so of the standard groups only Profit and Loss is
    split. A starting point, not a proven safe size."""

    max_fields_per_call: int = 110
    follow_up_rounds: int = 2

    def __post_init__(self) -> None:
        if self.max_fields_per_call < 1 or self.follow_up_rounds < 0:
            raise ValueError("a call needs at least one Field, and rounds cannot be negative")


DEFAULT_CALL_LIMITS: Final = CallLimits()


def call_limits_of(client: object) -> CallLimits:
    """The limits `client` was configured with, else the defaults."""
    limits = getattr(client, "call_limits", None)
    return limits if isinstance(limits, CallLimits) else DEFAULT_CALL_LIMITS


def formula_paths(fields: Sequence[FieldDefinition]) -> dict[str, tuple[str, ...]]:
    """Per Field id, the derived totals it feeds, outermost first: `NLFA` is
    in `WOANL`, which is in `TOTOTEXP`. () when no formula uses it."""
    parent: dict[str, str] = {}
    for f in fields:
        if f.tag and f.derivation is not None:
            for tag, _weight in f.derivation.inputs:
                parent.setdefault(tag, f.tag)
    out: dict[str, tuple[str, ...]] = {}
    for f in fields:
        path: list[str] = []
        above = parent.get(f.tag) if f.tag else None
        while above is not None and above not in path:
            path.append(above)
            above = parent.get(above)
        out[f.field_id] = tuple(reversed(path))
    return out


def _shared(a: FieldSpec, b: FieldSpec) -> int:
    """How many formulas a cut between `a` and `b` would divide."""
    n = 0
    for x, y in zip(a.formula_path, b.formula_path, strict=False):
        if x != y:
            break
        n += 1
    return n


def split_fields(fields: Sequence[FieldSpec], max_fields: int) -> list[tuple[FieldSpec, ...]]:
    """`fields` in order, in as few parts of at most `max_fields` as possible.
    Each cut falls where it divides the fewest formulas, then nearest to an
    even split."""
    n = len(fields)
    parts = -(-n // max_fields)
    out: list[tuple[FieldSpec, ...]] = []
    start = 0
    for left in range(parts, 1, -1):  # parts still to make, this one included
        lowest = max(start + 1, n - (left - 1) * max_fields)
        highest = min(start + max_fields, n - (left - 1))
        even = start + (n - start) / left
        cut = min(range(lowest, highest + 1),
                  key=lambda c: (_shared(fields[c - 1], fields[c]), abs(c - even)))
        out.append(tuple(fields[start:cut]))
        start = cut
    if start < n:
        out.append(tuple(fields[start:]))
    return out


def call_bounds(fields: Sequence[FieldSpec], limits: CallLimits) -> tuple[int, int]:
    """(calls when every reply is complete, the most the limits allow) to
    read `fields` from one Report. Retries of a failed request are not
    counted: Azure bills no tokens for those."""
    first = sum(len(split_fields(u.fields, limits.max_fields_per_call))
                for u in group_fields_by_unit(fields))
    return first, first * (1 + limits.follow_up_rounds)
