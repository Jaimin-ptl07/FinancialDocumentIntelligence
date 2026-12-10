"""Retrieval groups, hashing and engine specs: a Field's group
(`resolve_group`), the part of a Field that changes what the model reads
(`definition_hash`, `schema_hash`) and the engine's `FieldSpec`
(`to_field_spec`). Cut out of `fdi.modules.extraction.domain.schema` (Task 13 fix round 1);
bodies verbatim."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence

from fdi.modules.extraction.domain.extractor import FieldSpec
from fdi.modules.extraction.domain.schema.definitions import (
    _MAX_TEXT,
    STATEMENT_LABELS,
    FieldDefinition,
    GroupDefinition,
)
from fdi.modules.extraction.domain.schema.parsing import (
    field_to_mapping,
    group_to_mapping,
)

# --------------------------------------------------------------------------
# Groups, hashing, engine specs
# --------------------------------------------------------------------------


def resolve_group(f: FieldDefinition, groups: Mapping[str, GroupDefinition]) -> GroupDefinition:
    """The retrieval group `f` is read in: the one it names, else automatic
    (see module docstring -- never sibling-dependent)."""
    if f.group is not None and f.group in groups:
        return groups[f.group]
    if f.statement:
        label = STATEMENT_LABELS.get(f.statement, f.statement.replace("_", " ").title())
        return GroupDefinition(
            key=f"auto:statement:{f.statement}", title=label,
            retrieval_query=f"{label} statement", statement=f.statement,
        )
    query = " ".join(p for p in (f.name, f.description, " ".join(f.aliases)) if p)
    return GroupDefinition(key=f"auto:field:{f.field_id}", title=f.name,
                           retrieval_query=query[:_MAX_TEXT], locator_keywords=f.aliases)


def _canonical(obj: object) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def definition_hash(f: FieldDefinition, group: GroupDefinition) -> str:
    """Hash of exactly what changes what the model reads for `f` (ADR-0004).
    Position, `required` and validation rules are judged after reading and
    are deliberately excluded."""
    body = {
        "name": f.name, "description": f.description, "data_type": f.data_type,
        "unit": f.unit, "instructions": f.instructions, "statement": f.statement,
        "tag": f.tag, "aliases": list(f.aliases), "note_aliases": list(f.note_aliases),
        "periods": list(f.periods), "allowed_values": list(f.allowed_values),
        "origin": f.origin,
        "derivation": None if f.derivation is None else {
            "method": f.derivation.method,
            "inputs": [[t, w] for t, w in f.derivation.inputs],
        },
        "group": {
            "title": group.title, "retrieval_query": group.retrieval_query,
            "locator_keywords": list(group.locator_keywords),
            "basis_preference": group.basis_preference,
        },
    }
    return _sha256(_canonical(body))


def schema_hash(fields: Sequence[FieldDefinition], groups: Sequence[GroupDefinition],
                review_threshold: float) -> str:
    """Hash of a whole definition, order included: what a version records,
    and how "the draft equals the latest version" is decided."""
    return _sha256(_canonical({
        "fields": [field_to_mapping(f) for f in fields],
        "groups": [group_to_mapping(g) for g in groups],
        "review_threshold": review_threshold,
    }))


def to_field_spec(f: FieldDefinition, group: GroupDefinition) -> FieldSpec:
    """The engine's view of an extracted Field. `field_path` (the key the
    model answers under) is the tag when there is one, else the Field id --
    both unique within a version."""
    keywords: list[str] = []
    for k in (*f.aliases, *group.locator_keywords):
        if k not in keywords:
            keywords.append(k)
    prompt = f.instructions
    if f.unit:
        prompt = f"{prompt} Unit: {f.unit}."
    if f.allowed_values:
        prompt = f"{prompt} Answer with one of: {', '.join(f.allowed_values)}."
    return FieldSpec(
        field_name=f.name, data_type=f.data_type, retrieval_query=group.retrieval_query,
        keywords=tuple(keywords), extraction_prompt=prompt,
        enum_values=f.allowed_values or None, module_id=-1,
        module_name=group.title, module_key=group.statement or "", unit_id=group.key,
        unit_title=group.title, statement_type=group.statement,
        field_path=f.tag or f.field_id, periods=f.periods,
        locator_keywords=group.locator_keywords, basis_preference=group.basis_preference,
        tag=f.tag or "", origin=f.origin, note_aliases=f.note_aliases,
    )
