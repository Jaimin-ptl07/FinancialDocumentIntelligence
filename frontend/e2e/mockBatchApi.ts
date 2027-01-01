import type { Page } from "@playwright/test";

import type { Batch, BatchDetail, BatchReport } from "../lib/api/schema";
import { batch, batchDetail } from "../test/batchFixtures";
import states from "../test/processing-states.json";
import { COMPANY, SHELL, mockApi, uploadOf } from "./mockApi";

/** The answers the Batch journey needs, for a run without a backend. The first
 *  Report is refused by OCR; the others finish once the Batch was resumed. */
export async function mockBatchApi(page: Page) {
  let now: Partial<Batch> | null = null;
  let resumed = false;
  const reports: BatchReport[] = [];

  const become = (r: BatchReport, state: Exclude<keyof typeof states, "base">, over = {}) => {
    r.processing = { ...states.base, ...states[state], ...over } as BatchReport["processing"];
    if (state === "finished" || state === "stopped") {
      r.outcome = state === "finished" ? "complete" : "stopped";
      r.minutes = 4;
      r.cost_inr = state === "finished" ? 41.5 : 0;
    }
  };
  /** One step further with every look. */
  const advance = () => {
    if (now?.status !== "running") return;
    for (const r of reports.filter((r) => r.outcome === null)) {
      const next = r.processing?.state === "waiting" ? "processing" : r === reports[0] ? "stopped" : "finished";
      if (next === "processing" || resumed) become(r, next);
    }
    if (reports.every((r) => r.outcome)) now = { ...now, status: "finished", finished_at: new Date().toISOString() };
  };
  const shown = (): BatchDetail => {
    const spent = reports.reduce((sum, r) => sum + r.cost_inr, 0);
    return { ...batchDetail(structuredClone(reports)), ...now, spent_inr: spent };
  };
  const change = (to: Partial<Batch>) => {
    now = { ...now, ...to };
    return shown();
  };

  await mockApi(page, [
    ...SHELL,
    ["GET", /^\/api\/v1\/admin\/llm-registry\/context$/, () => ({ is_admin: true })],
    ["GET", /^\/api\/v1\/companies\/c1\/reports$/, () => ({ reports: [] })],
    ["GET", /^\/api\/v1\/batches$/, () => ({ batches: now ? [batch({ ...now, outcomes: shown().outcomes })] : [], total: now ? 1 : 0 })],
    ["POST", /^\/api\/v1\/batches$/, (route) =>
      change({ ...(route.request().postDataJSON() as Partial<Batch>), id: "b1", status: "draft" })],
    ["GET", /^\/api\/v1\/batches\/b1$/, () => { advance(); return shown(); }],
    ["POST", /^\/api\/v1\/companies\/c1\/reports$/, (route) => {
      const { filename, fiscalYear, batchId } = uploadOf(route);
      if (batchId !== "b1") throw new Error("the upload did not name the Batch");
      const r: BatchReport = {
        doc_id: `d${reports.length + 1}`, filename, outcome: null, minutes: null, cost_inr: 0, failures: [], processing: null,
      };
      become(r, "waiting", { ahead: null, message: "Waiting for its Batch to start" });
      reports.push(r);
      return { report: { doc_id: r.doc_id, filename, fiscal_year: fiscalYear, company_id: COMPANY.id }, created: true,
        ingestion_started: false, batch_refused: null };
    }],
    ["POST", /^\/api\/v1\/batches\/b1\/start$/, () => change({ status: "running", started_at: new Date().toISOString() })],
    ["POST", /^\/api\/v1\/batches\/b1\/pause$/, () => change({ status: "paused", pause_reason: "person" })],
    ["POST", /^\/api\/v1\/batches\/b1\/resume$/, () => { resumed = true; return change({ status: "running", pause_reason: null }); }],
  ]);
}
