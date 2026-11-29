/** `/api/v1/extraction-schemas` shapes for the schema builder tests (#86). */

import type { ExtractionSchemaSummary, SchemaDraft, SchemaField, SchemaVersion } from "@/lib/api/schema";

export const field = (id: string, name: string, extra: Partial<SchemaField> = {}): SchemaField => ({
  field_id: id, name, description: "", data_type: "decimal", unit: "INR crore", instructions: "",
  statement: null, group: "pl", tag: null, aliases: [], note_aliases: [], periods: [],
  allowed_values: [], origin: "extracted", derivation: null, required: false, validation: {},
  extra: {}, definition_hash: null, ...extra,
});

export const groups = [
  { key: "pl", title: "Profit and loss", retrieval_query: "p&l", locator_keywords: [], basis_preference: "consolidated", statement: null },
];

export const summary = (extra: Partial<ExtractionSchemaSummary> = {}): ExtractionSchemaSummary => ({
  id: "s1", name: "My schema", description: "", is_standard: false, owned_by_me: true,
  owner_user_id: "u1", owner_kind: "me", owner_email: "me@example.test", latest_version: 1,
  field_count: 1,
  draft: { revision: 4, base_version: 1, field_count: 1, unpublished: false, change_count: 0, added: 0, removed: 0, changed: 0 },
  forked_from: null, last_run_at: null, created_at: "2026-11-01T00:00:00Z", updated_at: "2026-11-01T00:00:00Z",
  ...extra,
});

export const standard = (): ExtractionSchemaSummary => summary({
  id: "std", name: "FDI standard", is_standard: true, owned_by_me: false, owner_user_id: null,
  owner_kind: "fdi", owner_email: null, latest_version: 4, field_count: 2,
});

export const draft = (
  revision: number,
  fields: SchemaField[],
  changes: Partial<SchemaDraft["changes"]> = {},
  base: number | null = 1,
): SchemaDraft => {
  const c = { added: [], removed: [], changed: [], ...changes };
  return {
    schema_id: "s1", revision, base_version: base, review_threshold: 0.6,
    unpublished: c.added.length + c.removed.length + c.changed.length > 0,
    groups, fields, changes: c,
  };
};

export const version = (schemaId: string, v: number, fields: SchemaField[]): SchemaVersion => ({
  schema_id: schemaId, version: v, definition_hash: `h${v}`, field_count: fields.length, notes: `note ${v}`,
  published_by: "u1", published_by_email: "me@example.test", published_at: "2026-11-02T10:00:00Z",
  source_version: null, review_threshold: 0.6, groups, fields,
});
