/** Financial facts as `/api/v1` answers them, for the Company screens'
 *  tests: whole shapes, with realistic rupee amounts (`normalised`). */

import type { Fact, History, MetricResult, Observation } from "@/lib/api/schema";

export const croreUnit = { label: "₹ crore", currency: "INR", scale: "10000000", printed: "₹ in crore", source: "table" };

const CRORE = 10_000_000;

export const observation = (over: Partial<Observation> = {}): Observation => ({
  id: "o1", doc_id: "doc-26", doc_key: "acme-2026.pdf", version: 1, report_fiscal_year: "FY2025-26",
  column: "current", source: "statement", value: "250000", printed: "2,50,000", unit: croreUnit,
  normalised: String(250000 * CRORE), period_kind: "duration", period_end: "2026-03-31",
  label: "Revenue from operations", page: 84, table_index: 3, evidence_id: "ev-1",
  line_item_evidence_id: null, validation: "passed", confidence: null, inputs: [], ...over,
});

/** A fact of `crore` crore rupees for `concept` in `fiscalYear`. */
export function fact(concept: string, fiscalYear: string, crore: number, over: Partial<Fact> = {}): Fact {
  const evidence = `ev-${concept}-${fiscalYear}`;
  const selected = observation({
    id: `o-${concept}-${fiscalYear}`, value: String(crore), printed: String(crore),
    normalised: String(crore * CRORE), evidence_id: evidence, report_fiscal_year: fiscalYear,
  });
  return {
    concept, fiscal_year: fiscalYear, basis: "consolidated", status: "reported",
    value: String(crore), printed: String(crore), unit: croreUnit, normalised: String(crore * CRORE),
    period_kind: "duration", period_end: null, validation: "passed", restated: false, restatement: null,
    sources_differ: null, derived: null, evidence_ids: [evidence], selected, observations: [], checks: [],
    ...over,
  };
}

/** A history: `{ CONCEPT: { "FY2025-26": 255324, "FY2024-25": null } }`
 *  (null is a gap). Fiscal years are listed oldest first, as the API does. */
export function history(
  figures: Record<string, Record<string, number | null>>,
  basis: "consolidated" | "standalone" = "consolidated",
): History {
  const years = [...new Set(Object.values(figures).flatMap((row) => Object.keys(row)))].sort();
  return {
    company_id: "c1",
    basis,
    fiscal_years: years,
    rows: Object.entries(figures).map(([concept, row]) => ({
      concept,
      cells: years.map((fiscal_year) => {
        const crore = row[fiscal_year];
        return crore === null || crore === undefined
          ? { fiscal_year, fact: null, gap: "not reported in any Report read" }
          : { fiscal_year, fact: fact(concept, fiscal_year, crore, { basis }), gap: null };
      }),
    })),
  };
}

export const metricResult = (over: Partial<MetricResult> = {}): MetricResult => ({
  metric: "pat_margin", company_id: "c1", fiscal_year: "FY2025-26", basis: "consolidated", status: "ok",
  value: "19.0", unit: "percent", formula: "PATR / revenue x 100", inputs: [], reasons: [], warnings: [],
  normalised: null, period_end: null, ...over,
});
