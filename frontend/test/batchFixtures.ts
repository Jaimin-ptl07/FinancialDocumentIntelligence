/** Batches as `/api/v1/batches` answers them. */

import type { Batch, BatchDetail, BatchReport } from "@/lib/api/schema";
import { processingIn } from "./fixtures";

const NONE = { unfinished: 0, complete: 0, with_gaps: 0, stopped: 0, cancelled: 0 };

export const batch = (over: Partial<Batch> = {}): Batch => ({
  id: "b1", name: "Ten banks", owner_id: "u1", status: "draft", pause_reason: null, spending_limit_inr: 5000,
  spent_inr: 0, estimated_ocr_inr: 0, more_needed_inr: null, outcomes: NONE,
  created_at: "2027-01-01T10:00:00Z", started_at: null, finished_at: null, ...over,
});

export const batchReport = (n: number, over: Partial<BatchReport> = {}): BatchReport => ({
  doc_id: `d${n}`, filename: `bank-${n}.pdf`, outcome: null, minutes: null, cost_inr: 0, failures: [],
  processing: processingIn("waiting", { ahead: null, message: 'Waiting for the Batch "Ten banks" to start' }),
  ...over,
});

/** With `reports`, and the counts that follow from them unless given. */
export function batchDetail(reports: BatchReport[], over: Partial<BatchDetail> = {}): BatchDetail {
  const outcomes = { ...NONE };
  for (const r of reports) outcomes[r.outcome ?? "unfinished"] += 1;
  return { ...batch({ outcomes, estimated_ocr_inr: 500 * outcomes.unfinished }), reports, ...over };
}
