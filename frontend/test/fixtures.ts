/** Shapes the `/api/v1` handlers answer with in component tests -- whole, as
 *  the generated types require, with only what a test cares about changed. */

import type { CompanyReport, CompanySummary } from "@/lib/api/schema";

export const companyReport = (over: Partial<CompanyReport> = {}): CompanyReport => ({
  doc_id: "d26",
  doc_key: "company/c1/FY2025-26/annual_report",
  version: 1,
  filename: "acme-2026.pdf",
  fiscal_year: "FY2025-26",
  fiscal_year_confidence: "high",
  fiscal_year_reason: null,
  fiscal_year_method: null,
  period_start: "2025-04-01",
  period_end: "2026-03-31",
  report_type: "annual_report",
  company_id: "c1",
  link_status: "linked",
  link_method: "cin",
  link_reason: null,
  candidates: null,
  existing_report: null,
  last_change: null,
  bases_present: ["consolidated", "standalone"],
  processing_status: "ready",
  processing: {
    state: "finished", message: "Search ready. Figures ready", step: null, attempt: null, max_attempts: null,
    next_attempt_at: null, search: "ready", figures: "ready", updating: false, steps_done: 15, steps_total: 15,
    ahead: null, progress: null, gaps: [], can_retry: false, retry_cost_inr: null, retry_cost_basis: null,
    cost_inr: 0, steps: [],
  },
  page_count: 312,
  uploaded_at: "2026-11-29T10:00:00Z",
  stages_done: 15,
  stages_total: 15,
  failed_stage: null,
  ...over,
});

export const companySummary = (over: Partial<CompanySummary> = {}): CompanySummary => ({
  id: "c1",
  cin: "L17110MH1973PLC019786",
  name: "Reliance Industries Limited",
  sector: null,
  report_count: 0,
  latest_fiscal_year: null,
  last_activity_at: "2026-11-29T10:00:00Z",
  ...over,
});
