/** The pure half of the schema editor (#86): how a schema's Fields are
 *  arranged into a module/section tree, searched and reordered, and turned
 *  back into the body `PUT /draft` takes. No React, no fetch. */

import type { FieldInput, SchemaField, SchemaGroup, ValidationIssue } from "@/lib/api/schema";

/** A statement key as an analyst reads it (mirrors the backend's
 *  `fdi.modules.extraction.domain.schema.STATEMENT_LABELS`). */
export const STATEMENT_LABELS: Record<string, string> = {
  profit_and_loss: "Profit and Loss",
  assets: "Assets",
  liabilities: "Liabilities",
  equity: "Equity",
  cash_flow: "Cash Flow",
  balance_sheet: "Balance Sheet",
  notes: "Notes to Accounts",
};

export const DATA_TYPES = ["decimal", "integer", "string", "text", "date", "boolean", "enum", "list"] as const;

export interface TreeSection {
  key: string;
  title: string;
  /** The group's basis preference, when the section is a named group. */
  basis: string | null;
  fields: SchemaField[];
}

/** The section a Field sits in: its named group, else its statement, else
 *  "Other Fields" -- the same order the backend resolves a retrieval group. */
export function sectionOf(field: SchemaField, groups: SchemaGroup[]): { key: string; title: string; basis: string | null } {
  const group = field.group ? groups.find((g) => g.key === field.group) : undefined;
  if (group) return { key: `group:${group.key}`, title: group.title || group.key, basis: group.basis_preference };
  if (field.statement) {
    return { key: `statement:${field.statement}`, title: STATEMENT_LABELS[field.statement] ?? field.statement, basis: null };
  }
  return { key: "other", title: "Other Fields", basis: null };
}

/** Sections in the order their first Field appears; Fields in schema order. */
export function buildTree(fields: SchemaField[], groups: SchemaGroup[]): TreeSection[] {
  const sections = new Map<string, TreeSection>();
  for (const f of fields) {
    const s = sectionOf(f, groups);
    const section = sections.get(s.key) ?? { ...s, fields: [] };
    section.fields.push(f);
    sections.set(s.key, section);
  }
  return [...sections.values()];
}

/** A Field answers to its label, its tag and every alias it is printed
 *  under. Empty sections fall away. */
export function filterTree(sections: TreeSection[], query: string): TreeSection[] {
  const needle = query.trim().toLowerCase();
  if (!needle) return sections;
  const hit = (f: SchemaField) =>
    f.name.toLowerCase().includes(needle) ||
    (f.tag ?? "").toLowerCase().includes(needle) ||
    f.aliases.some((a) => a.toLowerCase().includes(needle));
  return sections
    .map((s) => ({ ...s, fields: s.fields.filter(hit) }))
    .filter((s) => s.fields.length > 0);
}

/** `fields` with `moving` placed just before `before` (or last when null).
 *  Unknown ids leave the order as it was. */
export function moveField(fields: SchemaField[], moving: string, before: string | null): SchemaField[] {
  const item = fields.find((f) => f.field_id === moving);
  if (!item || moving === before) return fields;
  const rest = fields.filter((f) => f.field_id !== moving);
  const at = before === null ? rest.length : rest.findIndex((f) => f.field_id === before);
  if (at < 0) return fields;
  return [...rest.slice(0, at), item, ...rest.slice(at)];
}

/** One step up (-1) or down (+1) in schema order -- the keyboard's way to
 *  do what dragging does. */
export function nudgeField(fields: SchemaField[], fieldId: string, step: -1 | 1): SchemaField[] {
  const i = fields.findIndex((f) => f.field_id === fieldId);
  const j = i + step;
  if (i < 0 || j < 0 || j >= fields.length) return fields;
  const out = [...fields];
  [out[i], out[j]] = [out[j], out[i]];
  return out;
}

function derivationIn(raw: Record<string, unknown>): { method: string; inputs: (string | Record<string, unknown>)[] } {
  return {
    method: typeof raw.method === "string" ? raw.method : "sum",
    inputs: Array.isArray(raw.inputs) ? (raw.inputs as (string | Record<string, unknown>)[]) : [],
  };
}

/** The body entry for a Field: exactly what was read, which `PUT /draft`
 *  accepts back (its identity survives, so its cached reads do too). */
export function toFieldInput(f: SchemaField): FieldInput {
  return {
    field_id: f.field_id,
    name: f.name,
    description: f.description,
    data_type: f.data_type,
    unit: f.unit,
    instructions: f.instructions,
    statement: f.statement,
    group: f.group,
    tag: f.tag,
    aliases: f.aliases,
    note_aliases: f.note_aliases,
    periods: f.periods,
    allowed_values: f.allowed_values,
    origin: f.origin,
    derivation: f.origin === "derived" && f.derivation ? derivationIn(f.derivation) : null,
    required: f.required,
    validation: f.validation,
    extra: f.extra,
  };
}

/** A new, empty Field with a fresh identity (the server accepts a client
 *  UUID as a new Field's id). */
export function newField(id: string, group: string | null): SchemaField {
  return {
    field_id: id,
    name: "New Field",
    description: "",
    data_type: "decimal",
    unit: null,
    instructions: "",
    statement: null,
    group,
    tag: null,
    aliases: [],
    note_aliases: [],
    periods: [],
    allowed_values: [],
    origin: "extracted",
    derivation: null,
    required: false,
    validation: {},
    extra: {},
    definition_hash: null,
  };
}

/** Do two Field lists differ (order included)? Cheap enough for a draft. */
export function sameFields(a: SchemaField[], b: SchemaField[]): boolean {
  if (a.length !== b.length) return false;
  return a.every((f, i) => JSON.stringify(toFieldInput(f)) === JSON.stringify(toFieldInput(b[i])));
}

/** Issues by the Field they are about; issues about no Field under "". */
export function issuesByField(issues: ValidationIssue[]): Map<string, ValidationIssue[]> {
  const out = new Map<string, ValidationIssue[]>();
  for (const issue of issues) {
    const key = issue.field_id ?? "";
    out.set(key, [...(out.get(key) ?? []), issue]);
  }
  return out;
}

/** "Draft — 3 changes since v5", or where the draft stands otherwise. */
export function draftLabel(changes: number, base: number | null, unpublished: boolean): string {
  if (base === null) return unpublished ? "Draft — not yet published" : "Empty draft — nothing published yet";
  if (!unpublished) return `No changes since v${base}`;
  // Order, groups or the review threshold changed, but no Field did.
  if (changes === 0) return `Draft — unpublished changes since v${base}`;
  return `Draft — ${changes} ${changes === 1 ? "change" : "changes"} since v${base}`;
}
