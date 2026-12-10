"""Whole-schema rules: what makes a set of Fields valid (`validate_fields`)
and the issues a review shows (`review_fields`, `SchemaIssue`).
Cut out of `fdi.modules.extraction.domain.schema` (Task 13 fix round 1);
bodies verbatim."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from fdi.modules.extraction.domain.schema.definitions import (
    MAX_FIELDS,
    MAX_GROUPS,
    NUMERIC_DATA_TYPES,
    FieldDefinition,
    GroupDefinition,
)

# --------------------------------------------------------------------------
# Whole-schema rules
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class SchemaIssue:
    """One problem found in a set of Fields. An `error` blocks publishing (and
    saving a draft); a `warning` is advice the analyst may ignore. `field_id`
    and `group` say where it is, when it is about one Field or group."""

    severity: str  # "error" | "warning"
    message: str
    field_id: str | None = None
    group: str | None = None


def _error(message: str, field_id: str | None = None,
           group: str | None = None) -> SchemaIssue:
    return SchemaIssue("error", message, field_id, group)


def _warning(message: str, field_id: str | None = None,
             group: str | None = None) -> SchemaIssue:
    return SchemaIssue("warning", message, field_id, group)


def _error_issues(fields: Sequence[FieldDefinition],
                  groups: Sequence[GroupDefinition]) -> list[SchemaIssue]:
    errors: list[SchemaIssue] = []
    if len(fields) > MAX_FIELDS:
        errors.append(_error(f"a schema holds at most {MAX_FIELDS} Fields"))
    if len(groups) > MAX_GROUPS:
        errors.append(_error(f"a schema holds at most {MAX_GROUPS} groups"))
    group_keys: set[str] = set()
    for g in groups:
        if g.key in group_keys:
            errors.append(_error(f"group {g.key!r} is defined twice", group=g.key))
        group_keys.add(g.key)
    # Names may repeat (the standard schema has many "Others"): the model
    # answers each Field under its tag or id, never its name.
    ids: set[str] = set()
    tags: dict[str, FieldDefinition] = {}
    for f in fields:
        if f.field_id in ids:
            errors.append(_error(f"Field id {f.field_id!r} appears twice", f.field_id))
        ids.add(f.field_id)
        if f.tag is not None:
            if f.tag in tags:
                errors.append(_error(f"tag {f.tag!r} appears twice", f.field_id))
            tags[f.tag] = f
        if f.group is not None and f.group not in group_keys:
            errors.append(_error(
                f"Field {f.name!r} names group {f.group!r}, which is not defined",
                f.field_id, f.group,
            ))
    for f in fields:
        if f.derivation is None:
            continue
        for tag, _w in f.derivation.inputs:
            if tag not in tags:
                errors.append(_error(
                    f"derived Field {f.name!r} uses tag {tag!r}, which no Field has",
                    f.field_id,
                ))
    errors.extend(_cycle_errors(fields, tags))
    return errors


def validate_fields(fields: Sequence[FieldDefinition],
                    groups: Sequence[GroupDefinition]) -> list[str]:
    """What makes a set of Fields publishable, one message per problem:
    unique ids and tags; named groups exist; derived inputs resolve to
    a tag of this set; no derivation cycle."""
    return [i.message for i in _error_issues(fields, groups)]


def review_fields(fields: Sequence[FieldDefinition],
                  groups: Sequence[GroupDefinition]) -> list[SchemaIssue]:
    """Every error `validate_fields` reports, then warnings: the legacy
    `/schema/validate` rules (`fdi.modules.documents.domain.schema.validate_extraction_schema`)
    carried over as far as they apply to Fields-as-data (#86).

    Carried over, as warnings because publishing has always allowed them:
    * the schema reads nothing (legacy: "modules" must be non-empty);
    * no Field carries a tag, so nothing maps onto the taxonomy (legacy
      concept gate: "declares no tagged concepts; it would map nothing");
    * a group no Field is read in (legacy: a unit's "fields" non-empty);
    * a derived Field with no inputs (legacy composition law: "derivation
      declared but the concept has no child concepts").
    New, because Fields-as-data allow them:
    * a `diff` with fewer than two inputs;
    * a numeric rule (min/max/non_negative) on a non-numeric Field;
    * two untagged Fields with one name in one group.

    Not carried over: the legacy shape rules (version string, modules ->
    retrieval_units -> fields nesting, `extraction_prompt` present) -- the
    parser enforces their equivalents (`field_from_mapping`,
    `group_from_mapping`) before a Field exists, and a Field without
    instructions gets the default ones."""
    issues = _error_issues(fields, groups)
    if not fields:
        issues.append(_warning("the schema has no Fields; a run would read nothing"))
    elif not any(f.tag for f in fields):
        issues.append(_warning(
            "no Field carries a tag; values cannot be matched to the standard "
            "taxonomy or compared with ground truth"
        ))
    used = {f.group for f in fields if f.group is not None}
    for g in groups:
        if g.key not in used:
            issues.append(_warning(
                f"group {g.key!r} has no Fields; it would be retrieved for nothing",
                group=g.key,
            ))
    seen_names: dict[tuple[str | None, str], str] = {}
    for f in fields:
        if f.origin == "derived" and f.derivation is not None:
            if not f.derivation.inputs:
                issues.append(_warning(
                    f"derived Field {f.name!r} has no inputs; it will always be empty",
                    f.field_id,
                ))
            elif f.derivation.method == "diff" and len(f.derivation.inputs) < 2:
                issues.append(_warning(
                    f"derived Field {f.name!r} subtracts with fewer than two inputs",
                    f.field_id,
                ))
        if f.data_type not in NUMERIC_DATA_TYPES:
            numeric = sorted(k for k in ("min", "max", "non_negative") if k in f.validation)
            if numeric:
                issues.append(_warning(
                    f"Field {f.name!r} is {f.data_type}, so its rule(s) {numeric} never apply",
                    f.field_id,
                ))
        if f.tag is None:
            key = (f.group or f.statement, f.name.casefold())
            if key in seen_names:
                issues.append(_warning(
                    f"two untagged Fields are named {f.name!r} in the same group; "
                    "a reviewer cannot tell them apart",
                    f.field_id, f.group,
                ))
            else:
                seen_names[key] = f.field_id
    return issues


def _cycle_errors(fields: Sequence[FieldDefinition],
                  tags: Mapping[str, FieldDefinition]) -> list[SchemaIssue]:
    state: dict[str, int] = {}  # 1 = on the stack, 2 = done
    errors: list[SchemaIssue] = []

    def visit(f: FieldDefinition) -> bool:
        if state.get(f.field_id) == 1:
            return True
        if state.get(f.field_id) == 2 or f.derivation is None:
            return False
        state[f.field_id] = 1
        for tag, _w in f.derivation.inputs:
            child = tags.get(tag)
            if child is not None and visit(child):
                return True
        state[f.field_id] = 2
        return False

    for f in fields:
        if f.field_id not in state and visit(f):
            errors.append(_error(
                f"derived Field {f.name!r} is part of a derivation cycle", f.field_id
            ))
            # mark the rest of the cycle done so each cycle is reported once
            for k, v in list(state.items()):
                if v == 1:
                    state[k] = 2
    return errors
