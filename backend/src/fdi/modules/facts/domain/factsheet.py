"""The derivation/coverage row view of a v4 field schema (`rows_from_schema`),
which `fog_reason` measures coverage against. No I/O. The factsheet this module
was named for went with `POST /factsheet/document` (#62)."""

from collections.abc import Mapping, Sequence


def rows_from_schema(schema: Mapping[str, object]) -> list[dict[str, object]]:
    """Reconstruct the derivation/coverage row view from a v4 field schema, so a
    factsheet can be built from (schema, extraction records) alone -- no separate
    normalized-taxonomy file at runtime. Walks modules -> units -> nested fields,
    emitting one row per tagged leaf (extracted or derived) with the block_id
    (unit_id), sr_no, particulars and origin the engines read."""
    statements: list[dict[str, object]] = []
    modules = schema.get("modules")
    if not isinstance(modules, list):
        return statements
    for m in modules:
        if not isinstance(m, Mapping):
            continue
        rows: list[dict[str, object]] = []
        units = m.get("retrieval_units")
        if isinstance(units, list):
            for u in units:
                if not isinstance(u, Mapping):
                    continue
                block = u.get("unit_id")
                fields = u.get("fields")
                if isinstance(fields, list):
                    _walk_schema_fields(fields, block if isinstance(block, str) else "", rows)
        statements.append({"statement": m.get("statement") or m.get("key"), "rows": rows})
    return statements


def _walk_schema_fields(
    fields: Sequence[object], block: str, out: list[dict[str, object]]
) -> None:
    for f in fields:
        if not isinstance(f, Mapping):
            continue
        children = f.get("fields")
        tag = f.get("tag")
        # Emit a row for EVERY tagged node, parents included -- a derived parent
        # (e.g. RM = its Current/Non-Current children) must still be computed.
        if isinstance(tag, str) and tag:
            out.append(_schema_row(f, block, tag))
        if isinstance(children, list) and children:
            _walk_schema_fields(children, block, out)


def _schema_row(f: Mapping[str, object], block: str, tag: str) -> dict[str, object]:
    row: dict[str, object] = {
        "block_id": block,
        "tag": tag,
        "sr_no": f.get("sr_no"),
        "particulars": f.get("field_name"),
        "origin": f.get("origin", "extracted"),
        "excluded": False,
        "is_section_header": False,
    }
    # Carry a v4.1 node's pre-resolved formula so derivation uses it directly
    # instead of re-parsing sr_no ranges.
    deriv = f.get("derivation")
    if isinstance(deriv, Mapping) and deriv.get("inputs"):
        inputs = deriv.get("inputs")
        row["inputs"] = list(inputs) if isinstance(inputs, list) else []
        row["method"] = deriv.get("method", "sum")
    return row
