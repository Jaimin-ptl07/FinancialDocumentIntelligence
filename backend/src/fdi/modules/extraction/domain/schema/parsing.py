"""Parsing a Field or group from a request or a stored row
(`field_from_mapping`, `group_from_mapping`) and back (`field_to_mapping`,
`group_to_mapping`); `default_instructions`.
Cut out of `fdi.modules.extraction.domain.schema` (Task 13 fix round 1);
bodies verbatim."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping

from fdi.modules.extraction.domain.schema.definitions import (
    _GROUP_KEY_RE,
    _MAX_LIST,
    _MAX_NAME,
    _MAX_TEXT,
    _TAG_RE,
    BASIS_PREFERENCES,
    DATA_TYPES,
    DERIVATION_METHODS,
    ORIGINS,
    STATEMENT_LABELS,
    VALIDATION_RULES,
    Derivation,
    FieldDefinition,
    GroupDefinition,
    SchemaInputError,
)

# --------------------------------------------------------------------------
# Parsing
# --------------------------------------------------------------------------


def _text(raw: Mapping[str, object], key: str, where: str, errors: list[str], *,
          required: bool = False, limit: int = _MAX_TEXT) -> str:
    value = raw.get(key)
    if value is None:
        if required:
            errors.append(f'{where}."{key}" is required')
        return ""
    if not isinstance(value, str):
        errors.append(f'{where}."{key}" must be a string')
        return ""
    value = value.strip()
    if required and not value:
        errors.append(f'{where}."{key}" must not be blank')
    if len(value) > limit:
        errors.append(f'{where}."{key}" is longer than {limit} characters')
    return value


def _optional_text(raw: Mapping[str, object], key: str, where: str,
                   errors: list[str]) -> str | None:
    value = _text(raw, key, where, errors, limit=_MAX_NAME)
    return value or None


def _str_list(raw: Mapping[str, object], key: str, where: str,
              errors: list[str]) -> tuple[str, ...]:
    value = raw.get(key)
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        errors.append(f'{where}."{key}" must be a list of strings')
        return ()
    if len(value) > _MAX_LIST:
        errors.append(f'{where}."{key}" holds more than {_MAX_LIST} entries')
    out: list[str] = []
    for v in value:
        v = v.strip()
        if v and v not in out:
            out.append(v[:_MAX_NAME])
    return tuple(out)


def _finite_number(value: object) -> bool:
    return (isinstance(value, int | float) and not isinstance(value, bool)
            and math.isfinite(float(value)))


def _validation(raw: Mapping[str, object], where: str, errors: list[str]) -> dict[str, object]:
    value = raw.get("validation")
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        errors.append(f'{where}."validation" must be an object')
        return {}
    out: dict[str, object] = {}
    for key, rule in value.items():
        path = f'{where}."validation"."{key}"'
        if key not in VALIDATION_RULES:
            errors.append(f"{path} is not one of {sorted(VALIDATION_RULES)}")
            continue
        if key in ("min", "max"):
            if not _finite_number(rule):
                errors.append(f"{path} must be a finite number")
                continue
        elif key == "non_negative":
            if not isinstance(rule, bool):
                errors.append(f"{path} must be true or false")
                continue
        elif key == "pattern":
            if not isinstance(rule, str) or not rule or len(rule) > 500:
                errors.append(f"{path} must be a regular expression of at most 500 characters")
                continue
            try:
                re.compile(rule)
            except re.error as exc:
                errors.append(f"{path} is not a valid regular expression: {exc}")
                continue
        elif key == "allowed_values" and (
            not isinstance(rule, list) or not rule
            or not all(isinstance(v, str) for v in rule)
        ):
            errors.append(f"{path} must be a non-empty list of strings")
            continue
        out[str(key)] = rule
    lo, hi = out.get("min"), out.get("max")
    if _finite_number(lo) and _finite_number(hi) and float(lo) > float(hi):  # type: ignore[arg-type]
        errors.append(f'{where}."validation" has min greater than max')
    return out


def _derivation(raw: Mapping[str, object], where: str, errors: list[str]) -> Derivation | None:
    value = raw.get("derivation")
    if value is None:
        return None
    path = f'{where}."derivation"'
    if not isinstance(value, Mapping):
        errors.append(f"{path} must be an object")
        return None
    method = value.get("method", "sum")
    if method not in DERIVATION_METHODS:
        errors.append(f'{path}."method" must be one of {sorted(DERIVATION_METHODS)}')
        return None
    inputs_raw = value.get("inputs")
    if not isinstance(inputs_raw, list):
        errors.append(f'{path}."inputs" must be a list')
        return None
    inputs: list[tuple[str, float]] = []
    for i, item in enumerate(inputs_raw):
        if isinstance(item, str) and item:
            inputs.append((item, 1.0))
        elif (isinstance(item, Mapping) and isinstance(item.get("tag"), str)
              and item.get("tag")):
            weight = item.get("weight", 1)
            if not _finite_number(weight):
                errors.append(f'{path}."inputs"[{i}]."weight" must be a finite number')
                continue
            inputs.append((str(item["tag"]), float(weight)))  # type: ignore[arg-type,unused-ignore]
        else:
            errors.append(f'{path}."inputs"[{i}] must be a tag or {{"tag", "weight"}}')
    return Derivation(method=str(method), inputs=tuple(inputs))


def default_instructions(name: str, description: str, statement: str | None) -> str:
    """What the model is told when a Field states no instructions of its own."""
    where = f" from the {STATEMENT_LABELS.get(statement, statement)} statement" if statement else ""
    text = (
        f"Extract the value of '{name}'{where}. Report the current reporting-year "
        "figure exactly as printed in the document's own reporting unit; return "
        "null if it is not present."
    )
    return f"{text} Meaning: {description}" if description else text


def field_from_mapping(raw: object, *, field_id: str, where: str = "field") -> FieldDefinition:
    """One Field from a request body or a stored draft entry. Raises
    `SchemaInputError` naming every problem at once. `field_id` is the
    caller's: an existing Field keeps its id, a new one gets a fresh one."""
    if not isinstance(raw, Mapping):
        raise SchemaInputError([f"{where} must be an object"])
    errors: list[str] = []
    name = _text(raw, "name", where, errors, required=True, limit=_MAX_NAME)
    description = _text(raw, "description", where, errors)
    data_type = raw.get("data_type", "decimal")
    if data_type not in DATA_TYPES:
        errors.append(f'{where}."data_type" must be one of {sorted(DATA_TYPES)}')
        data_type = "decimal"
    origin = raw.get("origin", "extracted")
    if origin not in ORIGINS:
        errors.append(f'{where}."origin" must be one of {sorted(ORIGINS)}')
        origin = "extracted"
    statement = _optional_text(raw, "statement", where, errors)
    group = _optional_text(raw, "group", where, errors)
    if group is not None and not _GROUP_KEY_RE.match(group):
        errors.append(f'{where}."group" must be 1-64 letters, digits or _.:-')
    tag = _optional_text(raw, "tag", where, errors)
    if tag is not None and not _TAG_RE.match(tag):
        errors.append(f'{where}."tag" must be 1-64 letters, digits or _./-')
    derivation = _derivation(raw, where, errors)
    if origin == "derived" and derivation is None:
        derivation = Derivation(method="sum", inputs=())
    if origin == "extracted" and derivation is not None:
        errors.append(f'{where}."derivation" is only allowed on a derived Field')
    periods = _str_list(raw, "periods", where, errors)
    if periods and set(periods) - {"current", "prior"}:
        errors.append(f'{where}."periods" may only hold "current" and "prior"')
    required = raw.get("required", False)
    if not isinstance(required, bool):
        errors.append(f'{where}."required" must be true or false')
        required = False
    extra = raw.get("extra", {})
    if not isinstance(extra, Mapping):
        errors.append(f'{where}."extra" must be an object')
        extra = {}
    unit = _optional_text(raw, "unit", where, errors)
    validation = _validation(raw, where, errors)
    aliases = _str_list(raw, "aliases", where, errors)
    note_aliases = _str_list(raw, "note_aliases", where, errors)
    allowed_values = _str_list(raw, "allowed_values", where, errors)
    if data_type == "enum" and not allowed_values:
        errors.append(f'{where}."allowed_values" is required for an enum Field')
    instructions = _text(raw, "instructions", where, errors)
    if errors:
        raise SchemaInputError(errors)
    if not instructions and origin == "extracted":
        instructions = default_instructions(name, description, statement)
    return FieldDefinition(
        field_id=field_id, name=name, description=description, data_type=str(data_type),
        unit=unit, instructions=instructions, statement=statement, group=group, tag=tag,
        aliases=aliases, note_aliases=note_aliases, periods=periods,
        allowed_values=allowed_values, origin=str(origin), derivation=derivation,
        required=required, validation=validation, extra=dict(extra),
    )


def field_to_mapping(f: FieldDefinition) -> dict[str, object]:
    """The stored/served shape of a Field; `field_from_mapping` reads it back."""
    out: dict[str, object] = {
        "field_id": f.field_id, "name": f.name, "description": f.description,
        "data_type": f.data_type, "unit": f.unit, "instructions": f.instructions,
        "statement": f.statement, "group": f.group, "tag": f.tag,
        "aliases": list(f.aliases), "note_aliases": list(f.note_aliases),
        "periods": list(f.periods), "allowed_values": list(f.allowed_values),
        "origin": f.origin, "required": f.required, "validation": dict(f.validation),
        "extra": dict(f.extra), "derivation": None,
    }
    if f.derivation is not None:
        out["derivation"] = {
            "method": f.derivation.method,
            "inputs": [{"tag": t, "weight": w} for t, w in f.derivation.inputs],
        }
    return out


def group_from_mapping(raw: object, *, where: str = "group") -> GroupDefinition:
    if not isinstance(raw, Mapping):
        raise SchemaInputError([f"{where} must be an object"])
    errors: list[str] = []
    key = _text(raw, "key", where, errors, required=True, limit=64)
    if key and not _GROUP_KEY_RE.match(key):
        errors.append(f'{where}."key" must be 1-64 letters, digits or _.:-')
    if key.startswith("auto:"):
        errors.append(f'{where}."key" may not start with "auto:" (reserved)')
    title = _text(raw, "title", where, errors, limit=_MAX_NAME) or key
    query = _text(raw, "retrieval_query", where, errors, required=True)
    keywords = _str_list(raw, "locator_keywords", where, errors)
    basis = raw.get("basis_preference", "standalone")
    if basis not in BASIS_PREFERENCES:
        errors.append(f'{where}."basis_preference" must be one of {sorted(BASIS_PREFERENCES)}')
        basis = "standalone"
    statement = _optional_text(raw, "statement", where, errors)
    if errors:
        raise SchemaInputError(errors)
    return GroupDefinition(key=key, title=title, retrieval_query=query,
                           locator_keywords=keywords, basis_preference=str(basis),
                           statement=statement)


def group_to_mapping(g: GroupDefinition) -> dict[str, object]:
    return {"key": g.key, "title": g.title, "retrieval_query": g.retrieval_query,
            "locator_keywords": list(g.locator_keywords),
            "basis_preference": g.basis_preference, "statement": g.statement}
