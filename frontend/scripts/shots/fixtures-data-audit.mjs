// Fixtures for the Audit log's screenshots (Phase 6). Invented events in the
// shape of AuditEventOut / AuditEventDetailOut; nothing here is read by the app.

const HOUR = 3_600_000;
const now = Date.now();
/** `days` back at about the same clock time, minus `hours`. */
const at = (days, hours = 0) => new Date(now - days * 24 * HOUR - hours * HOUR).toISOString();

const asha = { user_id: "u-asha", user_email: "asha.menon@fdi.example" };
const ravi = { user_id: "u-ravi", user_email: "ravi.iyer@fdi.example" };

const event = (id, when, who, over) => ({
  id,
  occurred_at: when,
  ...who,
  actor_kind: "user",
  company_id: null,
  workspace_id: null,
  details: {},
  request_id: `req-${id}`,
  source_table: null,
  ...over,
});

export const auditEvents = [
  event("ae-01", at(0, 0.4), asha, {
    action: "schema.published", path: "schema", subject_type: "extraction_schema", subject_id: "sc-ind-as",
    summary: "published version 4 of Ind AS financial statements",
    details: { name: "Ind AS financial statements", version: 4, field_count: 86, notes: "Adds EBITDA and finance costs; retires the combined tax line." },
  }),
  event("ae-02", at(0, 1.2), asha, {
    actor_kind: "agent", action: "approval.decided", path: "research", subject_type: "agent_approval", subject_id: "ap-7781f2c0",
    company_id: "c-tcs", summary: "approved the agent's request to run an extraction over 2 filings",
    details: { agent_run_id: "run-51ab", decision: "approved" },
  }),
  event("ae-03", at(0, 1.3), asha, {
    action: "conversation.message_posted", path: "research", subject_type: "conversation", subject_id: "v-1", company_id: "c-tcs",
    summary: "asked: How has TCS's operating margin moved over three years?",
    details: { title: "How has TCS's operating margin moved over three years?", agent_run_id: "run-51ab", company_ids: ["c-tcs"] },
  }),
  event("ae-04", at(0, 3), ravi, {
    action: "extraction_run.started", path: "extraction", subject_type: "extraction_run", subject_id: "xr-90c2d41e",
    summary: "started an Extraction run of Ind AS financial statements v3 over 3 Report(s)",
    details: { schema_id: "sc-ind-as", version: 3, report_ids: ["d-tcs-26", "d-ril-26", "d-infy-26"], field_ids: null },
  }),
  event("ae-05", at(0, 3.5), ravi, {
    action: "report.fiscal_year_corrected", path: "filings", subject_type: "report", subject_id: "d-ril-26", company_id: "c-ril",
    summary: "corrected the Fiscal year of RIL-Integrated-Annual-Report-2025-26.pdf",
    details: { filename: "RIL-Integrated-Annual-Report-2025-26.pdf", fiscal_year: ["FY2024-25", "FY2025-26"] },
  }),
  event("ae-06", at(1, 0.5), ravi, {
    action: "report.uploaded", path: "filings", subject_type: "report", subject_id: "d-ril-26", company_id: "c-ril",
    summary: "uploaded RIL-Integrated-Annual-Report-2025-26.pdf as version 1",
    details: { filename: "RIL-Integrated-Annual-Report-2025-26.pdf", version: 1, byte_size: 31000000 },
  }),
  event("ae-07", at(1, 2), ravi, {
    actor_kind: "system", action: "llm_registry.eval_finished", path: "registry", subject_type: "llm_prompt", subject_id: "extract.fields",
    summary: "finished the eval of extract.fields draft 7: 46 of 48 cases passed",
    details: { name: "extract.fields", passed: 46, total: 48 },
  }),
  event("ae-08", at(1, 4), asha, {
    action: "extracted_value.reviewed", path: "extraction", subject_type: "extracted_value", subject_id: "xv-3310aa7b", company_id: "c-infy",
    summary: "accepted Revenue from operations for Infosys Limited, FY2025-26",
    details: { review: "accepted", note: "Matches note 2.16 on page 281." },
  }),
  event("ae-09", at(1, 6), asha, {
    action: "workspace.company_added", path: "filings", subject_type: "workspace", subject_id: "w-it", company_id: "c-infy",
    summary: "added Infosys Limited to IT services peers",
    details: { name: "IT services peers" },
  }),
  event("ae-10", at(4, 1), ravi, {
    action: "report.deleted", path: "filings", subject_type: "report", subject_id: "d-airtel-25-dup", company_id: "c-airtel",
    summary: "deleted Bharti-Airtel-AR-2024-25 (duplicate).pdf",
    details: { filename: "Bharti-Airtel-AR-2024-25 (duplicate).pdf", version: 2 },
  }),
  event("ae-11", at(4, 2), ravi, {
    action: "report.link_corrected", path: "filings", subject_type: "report", subject_id: "d-airtel-25", company_id: "c-airtel",
    summary: "corrected the Company of Bharti-Airtel-AR-2024-25.pdf",
    details: { filename: "Bharti-Airtel-AR-2024-25.pdf", company_id: ["c-ril", "c-airtel"] },
  }),
  event("ae-12", at(4, 5), asha, {
    action: "company.created", path: "filings", subject_type: "company", subject_id: "c-lt", company_id: "c-lt",
    summary: "created Larsen & Toubro Limited", details: { name: "Larsen & Toubro Limited" },
  }),
  event("ae-13", at(9, 2), asha, {
    action: "schema.draft_edited", path: "schema", subject_type: "extraction_schema", subject_id: "sc-ind-as",
    summary: "edited the draft of Ind AS financial statements", details: { name: "Ind AS financial statements" },
  }),
];

const subjects = {
  "ae-01": { type: "extraction_schema", id: "sc-ind-as", exists: true, label: "Ind AS financial statements", attributes: {} },
  "ae-05": { type: "report", id: "d-ril-26", exists: true, label: "RIL-Integrated-Annual-Report-2025-26.pdf", attributes: { company_id: "c-ril" } },
};

const schemaDiff = {
  from_version: 3,
  to_version: 4,
  added: [
    { field_id: "f-ebitda", name: "EBITDA" },
    { field_id: "f-fincost", name: "Finance costs" },
    { field_id: "f-curtax", name: "Current tax" },
    { field_id: "f-deftax", name: "Deferred tax" },
  ],
  removed: [{ field_id: "f-tax", name: "Tax expense (combined)" }],
  changed: [
    { field_id: "f-rev", name: "Revenue from operations", changed: ["aliases", "description"] },
    { field_id: "f-eps", name: "Basic earnings per share", changed: ["unit"] },
  ],
};

const matches = (e, p) =>
  (!p.get("path") || e.path === p.get("path")) &&
  (!p.get("company_id") || e.company_id === p.get("company_id")) &&
  (!p.get("action") || e.action === p.get("action")) &&
  (!p.get("user_id") || e.user_id === p.get("user_id")) &&
  (!p.get("q") || `${e.summary} ${e.action}`.toLowerCase().includes(p.get("q").toLowerCase()));

export const routes = [
  ["GET", /^\/api\/v1\/audit-events$/, (url) => ({
    all_users: true,
    events: auditEvents.filter((e) => matches(e, url.searchParams)),
    next_cursor: url.searchParams.get("cursor") ? null : "page-2",
  })],
  ["GET", /^\/api\/v1\/audit-events\/([^/]+)$/, (_url, m) => {
    const e = auditEvents.find((x) => x.id === m[1]) ?? auditEvents[0];
    return {
      ...e,
      subject: subjects[e.id] ?? { type: e.subject_type, id: e.subject_id, exists: true, label: null, attributes: {} },
      agent_run: null,
    };
  }],
  ["GET", /^\/api\/v1\/extraction-schemas\/sc-ind-as\/versions\/4\/diff$/, schemaDiff],
];
