"""The FDI standard schema: how the v4.3 document becomes version 1 of the
standard schema (`compile_standard_schema`), with Field ids derived from its
tags (`standard_field_id`). Cut out of `fdi.modules.extraction.domain.schema` (Task 13 fix round 1);
bodies verbatim."""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from fdi.modules.extraction.domain.schema.definitions import (
    BASIS_PREFERENCES,
    DATA_TYPES,
    ORIGINS,
    STANDARD_FIELD_NAMESPACE,
    Derivation,
    FieldDefinition,
    GroupDefinition,
    SchemaInputError,
)
from fdi.modules.extraction.domain.schema.parsing import (
    field_from_mapping,
    field_to_mapping,
    parse_derivation,
)

# --------------------------------------------------------------------------
# The FDI standard schema (v4.3 document -> Fields)
# --------------------------------------------------------------------------


def standard_field_id(key: str) -> str:
    """Stable id of a standard Field: from its tag, or its path when it has
    none. Deterministic so a later standard version keeps the identity."""
    return str(uuid.uuid5(STANDARD_FIELD_NAMESPACE, key))


@dataclass(frozen=True)
class CompiledSchema:
    groups: tuple[GroupDefinition, ...]
    fields: tuple[FieldDefinition, ...]
    source_version: str


def _plain(value: object) -> object:
    """JSON-safe copy of standard-schema metadata kept under `extra`."""
    return json.loads(json.dumps(value, ensure_ascii=False, default=str))


_EXTRA_KEYS: Final = ("sr_no", "reconciliation", "classified_as", "reported",
                      "cash_flag", "waterfall", "sign_convention", "taxonomy_tag",
                      "legacy_tag", "role", "flow", "mirrors", "is_tax_effect")


def compile_standard_schema(doc: Mapping[str, object]) -> CompiledSchema:
    """The merged v4.3 standard document as groups + Fields.

    * one group per module retrieval unit (P&L, Assets, Liabilities, Equity,
      Cash Flow), queried "<Module> statement" -- the v4.2 precedent;
    * every TAGGED node becomes a Field with its own origin: a parent whose
      total is printed (origin `extracted`, e.g. `TOTEXPR`) is read, a
      `derived` node is computed from its `derivation` (never read);
    * an `extracted` parent's own `derivation` is a cross-check, not a
      formula: it is kept under `extra.reconciliation_inputs`;
    * a derived formula naming a tag no Field carries is emptied (see
      `_without_dangling`);
    * an untagged leaf is still a Field (identity from its path); an
      untagged, origin-less parent is only a container.
    Raises `SchemaInputError` when the document holds no Field at all."""
    groups: list[GroupDefinition] = []
    fields: list[FieldDefinition] = []
    modules = doc.get("modules")
    for m in modules if isinstance(modules, list) else []:
        if not isinstance(m, Mapping):
            continue
        module_name = str(m.get("name") or m.get("key") or "Statement")
        statement = m.get("statement")
        statement = statement if isinstance(statement, str) and statement else None
        units = m.get("retrieval_units")
        for u in units if isinstance(units, list) else []:
            if not isinstance(u, Mapping):
                continue
            key = str(u.get("unit_id") or module_name)
            basis = u.get("basis_preference")
            group = GroupDefinition(
                key=key, title=module_name,
                retrieval_query=str(u.get("retrieval_query") or f"{module_name} statement"),
                locator_keywords=tuple(
                    k for k in u.get("locator_keywords", []) if isinstance(k, str) and k
                ) if isinstance(u.get("locator_keywords"), list) else (),
                basis_preference=basis if basis in BASIS_PREFERENCES else "standalone",
                statement=statement,
            )
            groups.append(group)
            nodes = u.get("fields")
            _walk_standard(nodes if isinstance(nodes, list) else [], group=group,
                           module_name=module_name, path=key, out=fields)
    if not fields:
        raise SchemaInputError(["the standard schema document holds no Field"])
    version = doc.get("version")
    # Every Field must read back through the parser that loads stored rows:
    # a standard Field the API could not re-read would break at first use,
    # long after the import "succeeded". Refuse it here instead.
    errors: list[str] = []
    checked: list[FieldDefinition] = []
    for f in _without_dangling(fields):
        try:
            checked.append(field_from_mapping(field_to_mapping(f), field_id=f.field_id,
                                              where=f"field {f.tag or f.name!r}"))
        except SchemaInputError as exc:
            errors.extend(exc.errors)
    if errors:
        raise SchemaInputError(errors)
    return CompiledSchema(groups=tuple(groups), fields=tuple(checked),
                          source_version=version if isinstance(version, str) else "")


def _without_dangling(fields: Sequence[FieldDefinition]) -> list[FieldDefinition]:
    """A derived Field whose formula names a tag no Field carries cannot be
    computed. Summing the inputs that DO exist would print a confident wrong
    total, so its inputs are emptied (never computable) and the missing tags
    are kept under `extra.unresolved_inputs` for whoever fixes the source."""
    tags = {f.tag for f in fields if f.tag}
    out: list[FieldDefinition] = []
    for f in fields:
        if f.derivation is not None:
            missing = [t for t, _w in f.derivation.inputs if t not in tags]
            if missing:
                f = FieldDefinition(**{
                    **f.__dict__,
                    "derivation": Derivation(method=f.derivation.method, inputs=()),
                    "extra": {**f.extra, "unresolved_inputs": missing},
                })
        out.append(f)
    return out


def _walk_standard(nodes: Sequence[object], *, group: GroupDefinition, module_name: str,
                   path: str, out: list[FieldDefinition]) -> None:
    for i, node in enumerate(nodes):
        if not isinstance(node, Mapping):
            continue
        name = node.get("field_name")
        name = name.strip() if isinstance(name, str) else ""
        tag = node.get("tag")
        tag = tag if isinstance(tag, str) and tag else None
        children = node.get("fields")
        has_children = isinstance(children, list) and bool(children)
        origin = node.get("origin")
        node_path = f"{path}/{tag or name or i}"
        is_container = has_children and tag is None and origin not in ORIGINS
        if name and not is_container:
            out.append(_standard_field(node, name=name, tag=tag, path=node_path,
                                       group=group, module_name=module_name))
        if has_children:
            _walk_standard(children, group=group, module_name=module_name,  # type: ignore[arg-type]
                           path=node_path, out=out)


def _standard_field(node: Mapping[str, object], *, name: str, tag: str | None, path: str,
                    group: GroupDefinition, module_name: str) -> FieldDefinition:
    origin = "derived" if node.get("origin") == "derived" else "extracted"
    description = node.get("definition")
    description = description.strip() if isinstance(description, str) else ""
    data_type = node.get("data_type")
    data_type = data_type if data_type in DATA_TYPES else "decimal"
    extra: dict[str, object] = {k: _plain(node[k]) for k in _EXTRA_KEYS if k in node}
    derivation: Derivation | None = None
    raw_derivation = node.get("derivation")
    if isinstance(raw_derivation, Mapping):
        parsed_errors: list[str] = []
        parsed = parse_derivation({"derivation": raw_derivation}, "derivation", parsed_errors)
        if origin == "derived":
            derivation = parsed
        elif parsed is not None:
            extra["reconciliation_inputs"] = [
                {"tag": t, "weight": w} for t, w in parsed.inputs
            ]
    if origin == "derived" and derivation is None:
        derivation = Derivation(method="sum", inputs=())
    instructions = ""
    if origin == "extracted":
        instructions = (
            f"Extract the value of '{name}' from the {module_name} statement. Report "
            "the current reporting-year figure exactly as printed in the document's "
            "own reporting unit; return null if the line item is absent."
        )
        if description:
            instructions = f"{instructions} Meaning: {description}"
    aliases = node.get("aliases")
    note_aliases = node.get("note_aliases")
    return FieldDefinition(
        field_id=standard_field_id(tag or path), name=name, description=description,
        data_type=str(data_type), instructions=instructions, statement=group.statement,
        group=group.key, tag=tag,
        aliases=tuple(a for a in aliases if isinstance(a, str) and a)
        if isinstance(aliases, list) else (),
        note_aliases=tuple(a for a in note_aliases if isinstance(a, str) and a)
        if isinstance(note_aliases, list) else (),
        origin=origin, derivation=derivation, extra=extra,
    )
