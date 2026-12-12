// Fixtures for the Schemas & Extraction screenshots (Phase 6). Invented
// schemas, runs and values in the shape of the /api/v1 types; nothing here
// is read by the app.

const HOUR = 3_600_000;
const now = Date.now();
const ago = (hours) => new Date(now - hours * HOUR).toISOString();

const draftStatus = (over = {}) => ({
  revision: 1, base_version: null, field_count: 0, unpublished: false, change_count: 0, added: 0, removed: 0, changed: 0, ...over,
});

const schema = (id, name, over = {}) => ({
  id, name, description: "", is_standard: false, owned_by_me: true, owner_user_id: "u-asha", owner_kind: "me",
  owner_email: "asha.menon@fdi.example", latest_version: 1, field_count: 0, draft: draftStatus(), forked_from: null,
  last_run_at: null, created_at: ago(24 * 60), updated_at: ago(24 * 3), ...over,
});

export const schemas = [
  schema("s-std", "FDI standard statements", {
    is_standard: true, owned_by_me: false, owner_user_id: null, owner_kind: "fdi", owner_email: null,
    latest_version: 4, field_count: 86, draft: draftStatus({ base_version: 4, field_count: 86 }),
    last_run_at: ago(26), updated_at: ago(24 * 19),
  }),
  schema("s-it", "IT services key figures", {
    latest_version: 3, field_count: 12,
    draft: draftStatus({ revision: 14, base_version: 3, field_count: 13, unpublished: true, change_count: 2, added: 1, changed: 1 }),
    forked_from: { schema_id: "s-std", name: "FDI standard statements", version: 4 },
    last_run_at: ago(0.2), updated_at: ago(1.5),
  }),
  schema("s-bank", "Banking asset quality", {
    latest_version: 2, field_count: 18, draft: draftStatus({ revision: 6, base_version: 2, field_count: 18 }),
    last_run_at: ago(24 * 6), updated_at: ago(24 * 8),
  }),
  schema("s-seg", "Segment revenue by business", {
    latest_version: null, field_count: 0,
    draft: draftStatus({ revision: 3, base_version: null, field_count: 5, unpublished: true, change_count: 5, added: 5 }),
    updated_at: ago(24 * 2),
  }),
  schema("s-peer", "Telecom operating metrics", {
    owned_by_me: false, owner_user_id: "u-ravi", owner_kind: "other", owner_email: "ravi.iyer@fdi.example",
    latest_version: 5, field_count: 21, draft: draftStatus({ base_version: 5, field_count: 21 }), updated_at: ago(24 * 33),
  }),
];

const groups = [
  { key: "pl", title: "Profit and loss", retrieval_query: "statement of profit and loss", locator_keywords: ["revenue from operations", "profit for the year"], basis_preference: "consolidated", statement: "profit_and_loss" },
  { key: "bs", title: "Balance sheet", retrieval_query: "balance sheet", locator_keywords: ["total assets", "total equity"], basis_preference: "consolidated", statement: "balance_sheet" },
  { key: "cf", title: "Cash flow", retrieval_query: "statement of cash flows", locator_keywords: ["operating activities"], basis_preference: "consolidated", statement: "cash_flow" },
  { key: "ops", title: "Operating metrics", retrieval_query: "employees headcount attrition", locator_keywords: ["headcount", "attrition"], basis_preference: null, statement: null },
];

const field = (id, name, tag, group, over = {}) => ({
  field_id: id, name, description: "", data_type: "decimal", unit: "INR crore", instructions: "", statement: null, group, tag,
  aliases: [], note_aliases: [], periods: ["current", "prior"], allowed_values: [], origin: "extracted", derivation: null,
  required: false, validation: {}, extra: {}, definition_hash: `h-${id}`, ...over,
});

export const fields = [
  field("f-rev", "Revenue from operations", "RFOGRS", "pl", {
    required: true, validation: { non_negative: true },
    description: "Revenue from operations for the year, net of taxes collected on behalf of the government.",
    instructions: "Read the consolidated statement of profit and loss. Use the line 'Revenue from operations', not 'Total income'. Report the figure in crore; convert if the statement is in lakh or million.",
    aliases: ["Revenue from operations", "Income from operations", "Revenue from contracts with customers"],
  }),
  field("f-oi", "Other income", "OTHINC", "pl", { validation: { non_negative: true } }),
  field("f-emp", "Employee benefit expenses", "EMPEXP", "pl", { validation: { non_negative: true } }),
  field("f-pbt", "Profit before tax", "PBT", "pl"),
  field("f-pat", "Profit after tax", "PATR", "pl", { required: true }),
  field("f-opm", "Operating margin", "OPM", "pl", { unit: "%", origin: "extracted", data_type: "decimal" }),
  field("f-ta", "Total assets", "TOTAST", "bs", { validation: { non_negative: true } }),
  field("f-eq", "Total equity", "TOTEQ", "bs"),
  field("f-cash", "Cash and cash equivalents", "CASHEQ", "bs", { validation: { non_negative: true } }),
  field("f-cfo", "Cash from operating activities", "CFO", "cf"),
  field("f-capex", "Capital expenditure", "CAPEX", "cf", { validation: { non_negative: true } }),
  field("f-head", "Employee headcount", "HEADCT", "ops", { data_type: "integer", unit: null, periods: ["current"] }),
  field("f-attr", "Attrition rate", "ATTR", "ops", { unit: "%", periods: ["current"] }),
];

const draft = {
  schema_id: "s-it", revision: 14, base_version: 3, review_threshold: 0.6, unpublished: true, groups, fields,
  changes: {
    added: [fields[12]],
    removed: [],
    changed: [{ field_id: "f-rev", name: "Revenue from operations", changed: ["instructions"] }],
  },
};

const versions = [
  { version: 3, definition_hash: "h3", field_count: 12, notes: "Adds headcount; tightens the revenue instruction", published_by: "u-asha", published_by_email: "asha.menon@fdi.example", published_at: ago(24 * 9), source_version: null },
  { version: 2, definition_hash: "h2", field_count: 11, notes: "Adds cash flow Fields", published_by: "u-asha", published_by_email: "asha.menon@fdi.example", published_at: ago(24 * 30), source_version: null },
  { version: 1, definition_hash: "h1", field_count: 8, notes: "Forked from FDI standard statements v4", published_by: "u-asha", published_by_email: "asha.menon@fdi.example", published_at: ago(24 * 44), source_version: "4.3" },
];

const run = (id, over = {}) => ({
  id, schema_id: "s-it", version: 3, is_draft: false, draft_revision: null, draft_base_version: null, status: "succeeded",
  field_ids: null, forced_field_ids: [], counts: {}, reports: [], retry_of: null, job_id: `job-${id}`, error: null,
  created_at: ago(30), started_at: ago(30), finished_at: ago(29.9), duration_seconds: 372, started_by: "u-asha",
  started_by_email: "asha.menon@fdi.example", summary: { filled: 0, missing: 0, low_confidence: 0, reports: 0, reports_done: 0 },
  ...over,
});
const rep = (doc_id, status = "succeeded", error = null, counts = {}) => ({ doc_id, status, counts, error });

export const runs = [
  run("7c41d9e2-5a0b-4f3e-9b1d-2f6a8c0e1b34", {
    is_draft: true, version: null, draft_revision: 14, draft_base_version: 3, status: "running",
    created_at: ago(0.05), started_at: ago(0.05), finished_at: null, duration_seconds: null,
    counts: { extracted: 31 }, reports: [rep("d-tcs-26"), rep("d-tcs-25"), rep("d-infy-26", "running"), rep("d-infy-25", "queued")],
    summary: { filled: 24, missing: 2, low_confidence: 3, reports: 4, reports_done: 2 },
  }),
  run("b93f02a7-11c8-4d55-8e6a-90c1d4e7f2a1", {
    status: "partial", created_at: ago(5), started_at: ago(5), finished_at: ago(4.8), duration_seconds: 641,
    counts: { extracted: 33, needs_review: 4, failed: 11 },
    reports: [
      rep("d-tcs-26"), rep("d-tcs-25"), rep("d-infy-26"),
      rep("d-infy-25", "failed", "The model did not answer within 120 seconds on 3 attempts while reading the cash flow and operating metrics Fields.", { failed: 5 }),
      rep("d-ril-26", "failed", "No consolidated statement of profit and loss was found in the pages retrieved for this filing (searched pages 180 to 260).", { failed: 6 }),
    ],
    summary: { filled: 37, missing: 23, low_confidence: 4, reports: 5, reports_done: 5 },
  }),
  run("2e8a6c1f-73b4-4a90-bd02-5c9e1f3a7d68", {
    created_at: ago(30), started_at: ago(30), finished_at: ago(29.8), duration_seconds: 512, counts: { extracted: 44, needs_review: 4 },
    reports: [rep("d-tcs-26"), rep("d-tcs-25"), rep("d-infy-26"), rep("d-infy-25")],
    summary: { filled: 46, missing: 2, low_confidence: 4, reports: 4, reports_done: 4 },
  }),
  run("a14d7b90-0c2e-4b6f-a3d1-6e5f8b2c9d07", {
    version: 2, created_at: ago(24 * 12), started_at: ago(24 * 12), finished_at: ago(24 * 12 - 0.1), duration_seconds: 298,
    counts: { extracted: 22 }, reports: [rep("d-tcs-25"), rep("d-infy-25")],
    summary: { filled: 22, missing: 0, low_confidence: 1, reports: 2, reports_done: 2 },
  }),
];

const value = (field_id, v, over = {}) => ({
  field_id, status: "extracted", value: v, value_as_read: v, confidence: 0.93, basis: "consolidated", read_id: `r-${field_id}-${v}`,
  provenance: { page: 142 }, problems: [], review: null, derived_from: [], missing_inputs: [], error: null, read_at: ago(29.9), stale: false, ...over,
});

const columns = fields.slice(0, 12).map((f) => ({ field_id: f.field_id, name: f.name, tag: f.tag, origin: f.origin, data_type: f.data_type, unit: f.unit }));
const filing = (doc_id, doc_key, fiscal_year, company_id, figures, over = {}) => ({
  doc_id, doc_key, fiscal_year, company_id,
  values: columns.map((c, i) => value(c.field_id, figures[i], { provenance: { page: 140 + i * 3 }, ...(over[c.field_id] ?? {}) })),
});

const table = {
  schema_id: "s-it", version: 3, is_draft: false, columns,
  rows: [
    filing("d-tcs-26", "TCS-AR-2025-26", "FY2025-26", "c-tcs", [267021, 5120, 152340, 68210, 51150, 24.6, 164900, 98240, 9820, 51980, 4310, 612480],
      { "f-oi": { status: "needs_review", confidence: 0.52, problems: ["Two candidates on the page"] }, "f-emp": { status: "accepted" } }),
    filing("d-tcs-25", "TCS-AR-2024-25", "FY2024-25", "c-tcs", [255324, 3962, 145788, 65331, 48797, 24.3, 159629, 95409, 8342, 48908, 3937, 607979]),
    filing("d-infy-26", "INFY-AR-2025-26", "FY2025-26", "c-infy", [171540, 3890, 91230, 38120, 27910, 21.2, 151200, 96010, 24890, 35210, 2280, 331990],
      { "f-capex": { status: "not_found", value: null, value_as_read: null, confidence: null, provenance: {} } }),
    filing("d-infy-25", "INFY-AR-2024-25", "FY2024-25", "c-infy", [162990, 3600, 85950, 37608, 26750, 21.1, 148903, 96203, 24455, 35694, 2237, 323578],
      { "f-opm": { status: "corrected", value: 21.1, value_as_read: 2.11, confidence: 0.4 } }),
  ],
};

// The partly failed run also covered a Reliance filing it could not read.
const failedTable = {
  ...table,
  rows: [
    ...table.rows,
    {
      doc_id: "d-ril-26", doc_key: "RIL-AR-2025-26", fiscal_year: "FY2025-26", company_id: "c-ril",
      values: columns.map((c) => value(c.field_id, null, { status: "failed", value_as_read: null, confidence: null, provenance: {}, read_id: null, error: "No consolidated statement found" })),
    },
  ],
};

const summaryOf = (id) => schemas.find((s) => s.id === id) ?? schemas[1];

export const routes = [
  ["GET", /^\/api\/v1\/extraction-schemas$/, { schemas }],
  ["GET", /^\/api\/v1\/extraction-schemas\/([^/]+)$/, (_u, m) => summaryOf(m[1])],
  ["GET", /^\/api\/v1\/extraction-schemas\/[^/]+\/draft$/, draft],
  ["GET", /^\/api\/v1\/extraction-schemas\/[^/]+\/versions$/, { versions }],
  ["GET", /^\/api\/v1\/extraction-schemas\/[^/]+\/versions\/latest$/, { schema_id: "s-std", ...versions[0], review_threshold: 0.6, groups, fields }],
  ["GET", /^\/api\/v1\/extraction-schemas\/[^/]+\/versions\/\d+$/, () => ({ schema_id: "s-it", ...versions[0], review_threshold: 0.6, groups, fields: fields.slice(0, 12) })],
  ["GET", /^\/api\/v1\/extractions$/, { runs }],
  ["GET", /^\/api\/v1\/extractions\/compare$/, {
    run_a: runs[3], run_b: runs[2],
    reports: [
      { doc_id: "d-tcs-25", doc_key: "TCS-AR-2024-25", fiscal_year: "FY2024-25", company_id: "c-tcs" },
      { doc_id: "d-infy-25", doc_key: "INFY-AR-2024-25", fiscal_year: "FY2024-25", company_id: "c-infy" },
    ],
    reports_only_in_a: [], reports_only_in_b: ["d-tcs-26", "d-infy-26"],
    totals: { changed: 1, new: 2, lost: 0, unchanged: 19 },
    fields: [
      { key: "f-opm", name: "Operating margin", tag: "OPM", field_id_a: "f-opm", field_id_b: "f-opm", matched_by: "field_id", counts: { changed: 1, unchanged: 1 },
        cells: [
          { doc_id: "d-tcs-25", change: "unchanged", a: { value: 24.3, status: "extracted", confidence: 0.9, read_id: "a1" }, b: { value: 24.3, status: "extracted", confidence: 0.9, read_id: "b1" } },
          { doc_id: "d-infy-25", change: "changed", a: { value: 2.11, status: "extracted", confidence: 0.4, read_id: "a2" }, b: { value: 21.1, status: "corrected", confidence: 0.4, read_id: "b2" } },
        ] },
      { key: "f-head", name: "Employee headcount", tag: "HEADCT", field_id_a: null, field_id_b: "f-head", matched_by: null, counts: { new: 2 },
        cells: [
          { doc_id: "d-tcs-25", change: "new", a: null, b: { value: 607979, status: "extracted", confidence: 0.95, read_id: "b3" } },
          { doc_id: "d-infy-25", change: "new", a: null, b: { value: 323578, status: "extracted", confidence: 0.95, read_id: "b4" } },
        ] },
    ],
  }],
  ["GET", /^\/api\/v1\/extractions\/([^/]+)\/results$/, (_u, m) => (m[1] === runs[1].id ? failedTable : table)],
];
