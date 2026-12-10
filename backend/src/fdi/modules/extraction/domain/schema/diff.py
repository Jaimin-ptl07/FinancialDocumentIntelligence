"""What changed between two versions of a schema (`diff_fields`).
Cut out of `fdi.modules.extraction.domain.schema` (Task 13 fix round 1);
bodies verbatim."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from fdi.modules.extraction.domain.schema.definitions import (
    FieldDefinition,
)
from fdi.modules.extraction.domain.schema.parsing import (
    field_to_mapping,
)

# --------------------------------------------------------------------------
# Version diff
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class FieldChange:
    field_id: str
    name: str
    changed: tuple[str, ...]


@dataclass(frozen=True)
class FieldDiff:
    added: tuple[FieldDefinition, ...]
    removed: tuple[FieldDefinition, ...]
    changed: tuple[FieldChange, ...]


def diff_fields(old: Sequence[FieldDefinition], new: Sequence[FieldDefinition]) -> FieldDiff:
    """Fields added, removed and changed (which attributes) from `old` to
    `new`, matched by Field identity, in `new`'s order."""
    before = {f.field_id: field_to_mapping(f) for f in old}
    after_ids = {f.field_id for f in new}
    added: list[FieldDefinition] = []
    changed: list[FieldChange] = []
    for f in new:
        prev = before.get(f.field_id)
        if prev is None:
            added.append(f)
            continue
        cur = field_to_mapping(f)
        keys = tuple(sorted(k for k in cur if cur[k] != prev.get(k)))
        if keys:
            changed.append(FieldChange(field_id=f.field_id, name=f.name, changed=keys))
    removed = tuple(f for f in old if f.field_id not in after_ids)
    return FieldDiff(added=tuple(added), removed=removed, changed=tuple(changed))
