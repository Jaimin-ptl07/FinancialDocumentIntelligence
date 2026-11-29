/** `/api/v1/extractions` shapes for the schema Extraction tab tests (#87). */

import type {
  CompanyReport,
  ExtractedValue,
  ExtractionRun,
  ResultTable,
  RunComparison,
} from "@/lib/api/schema";

export const run = (id: string, extra: Partial<ExtractionRun> = {}): ExtractionRun => ({
  id, schema_id: "s1", version: 1, is_draft: false, draft_revision: null, draft_base_version: null,
  status: "succeeded", field_ids: null, forced_field_ids: [], counts: { extracted: 2 },
  reports: [{ doc_id: "d1", status: "succeeded", counts: {}, error: null }],
  retry_of: null, job_id: "j1", error: null, created_at: "2026-11-20T10:00:00Z",
  started_at: "2026-11-20T10:00:00Z", finished_at: "2026-11-20T10:01:05Z", duration_seconds: 65,
  started_by: "u1", started_by_email: "me@example.test",
  summary: { filled: 2, missing: 1, low_confidence: 1, reports: 1, reports_done: 1 },
  ...extra,
});

export const draftRun = (id: string, extra: Partial<ExtractionRun> = {}) =>
  run(id, { version: null, is_draft: true, draft_revision: 9, draft_base_version: 1, created_at: "2026-11-21T10:00:00Z", ...extra });

export const value = (fieldId: string, v: unknown, extra: Partial<ExtractedValue> = {}): ExtractedValue => ({
  field_id: fieldId, status: "needs_review", value: v, value_as_read: v, confidence: 0.5,
  basis: "consolidated", read_id: `read-${fieldId}`, provenance: { page: 12 }, problems: [], review: null,
  derived_from: [], missing_inputs: [], error: null, read_at: null, stale: false, ...extra,
});

export const results = (extra: Partial<ResultTable> = {}): ResultTable => ({
  schema_id: "s1", version: 1, is_draft: false,
  columns: [
    { field_id: "f1", name: "Revenue", tag: "REV", origin: "extracted", data_type: "decimal", unit: "INR crore" },
    { field_id: "f2", name: "Auditor", tag: "AUD", origin: "extracted", data_type: "string", unit: null },
  ],
  rows: [
    { doc_id: "d1", doc_key: "acme-2025", fiscal_year: "FY2024-25", company_id: "c1",
      values: [value("f1", 1000), value("f2", "Deloitte", { status: "extracted", confidence: 0.9 })] },
    { doc_id: "d2", doc_key: "other-2025", fiscal_year: "FY2024-25", company_id: "c2",
      values: [value("f1", 50), value("f2", "KPMG", { status: "extracted", confidence: 0.9 })] },
  ],
  ...extra,
});

export const comparison = (): RunComparison => ({
  run_a: run("run-a"), run_b: draftRun("run-b"),
  reports: [{ doc_id: "d1", doc_key: "acme-2025", fiscal_year: "FY2024-25", company_id: "c1" }],
  reports_only_in_a: [], reports_only_in_b: ["d9"],
  totals: { changed: 1, new: 1, lost: 1, unchanged: 1 },
  fields: [
    { key: "f1", name: "Revenue", tag: "REV", field_id_a: "f1", field_id_b: "f1", matched_by: "field_id",
      counts: { changed: 1 }, cells: [{ doc_id: "d1", change: "changed",
        a: { value: 100, status: "extracted", confidence: 0.9, read_id: "r1" },
        b: { value: 120, status: "extracted", confidence: 0.9, read_id: "r2" } }] },
    { key: "f9", name: "Capex", tag: "CAPEX", field_id_a: null, field_id_b: "f9", matched_by: null,
      counts: { new: 1 }, cells: [{ doc_id: "d1", change: "new", a: null,
        b: { value: 7, status: "extracted", confidence: 0.9, read_id: "r3" } }] },
    { key: "f2", name: "Auditor", tag: "AUD", field_id_a: "f2", field_id_b: "f2", matched_by: "field_id",
      counts: { lost: 1 }, cells: [{ doc_id: "d1", change: "lost",
        a: { value: "Deloitte", status: "extracted", confidence: 0.9, read_id: "r4" },
        b: { value: null, status: "not_found", confidence: null, read_id: "r5" } }] },
    { key: "f3", name: "Other income", tag: "OI", field_id_a: "f3-old", field_id_b: "f3", matched_by: "tag",
      counts: { unchanged: 1 }, cells: [{ doc_id: "d1", change: "unchanged",
        a: { value: 5, status: "extracted", confidence: 0.9, read_id: "r6" },
        b: { value: 5, status: "extracted", confidence: 0.9, read_id: "r7" } }] },
  ],
});

export const companyReport = (docId: string, fiscalYear: string | null, extra: Partial<CompanyReport> = {}) =>
  ({
    doc_id: docId, doc_key: `k-${docId}`, version: 1, filename: `${docId}.pdf`, fiscal_year: fiscalYear,
    fiscal_year_confidence: null, fiscal_year_reason: null, fiscal_year_method: null, period_start: null,
    period_end: null, report_type: "annual_report", company_id: "c1", link_status: "confirmed", link_method: null,
    link_reason: null, candidates: [], last_change: null, bases_present: [], processing_status: "ready",
    ...extra,
  }) as unknown as CompanyReport;
