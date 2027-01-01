// Batches as the API gives them (#229).

import { processingIn } from "./fixtures-processing.mjs";

const NONE = { unfinished: 0, complete: 0, with_gaps: 0, stopped: 0, cancelled: 0 };

export const batch = (over = {}) => ({
  id: "b-it", name: "IT services FY2024-26", owner_id: "u1", status: "draft", pause_reason: null, spending_limit_inr: 5000,
  spent_inr: 0, estimated_ocr_inr: 0, more_needed_inr: null, outcomes: NONE,
  created_at: "2027-01-01T10:00:00Z", started_at: null, finished_at: null, ...over,
});

const held = processingIn("waiting", { ahead: null, message: "Waiting for its Batch to start" });
export const batchReport = (filename, over = {}) => ({
  doc_id: filename, filename, outcome: null, minutes: null, cost_inr: 0, failures: [], processing: held, ...over,
});

export function detail(reports, over = {}) {
  const outcomes = { ...NONE };
  for (const r of reports) outcomes[r.outcome ?? "unfinished"] += 1;
  return { ...batch({ outcomes, estimated_ocr_inr: 336 * outcomes.unfinished }), reports, ...over };
}

const LIST = [
  batch({ id: "b-draft", name: "Ten private banks" }),
  batch({ status: "running", spent_inr: 2140, outcomes: { ...NONE, unfinished: 4, complete: 6, with_gaps: 1, stopped: 1 } }),
  batch({ id: "b-limit", name: "Automobile manufacturers, five years", status: "paused", pause_reason: "spending_limit",
    spent_inr: 4990, more_needed_inr: 326.5, outcomes: { ...NONE, unfinished: 14, complete: 21 } }),
  batch({ id: "b-done", name: "Cement", status: "finished", spent_inr: 1820.4, outcomes: { ...NONE, complete: 9, with_gaps: 1 } }),
];

export const listRoute = (batches) => ["GET", /^\/api\/v1\/batches$/, { batches, total: batches.length }];
export const batchRoute = (answer) => ["GET", /^\/api\/v1\/batches\/[^/]+$/, answer];

export const routes = [
  listRoute(LIST),
  ["GET", /^\/api\/v1\/admin\/llm-registry\/context$/, { is_admin: true }],
];
