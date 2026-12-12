/** The two or three headline figures a Company's preview shows: revenue,
 *  profit before tax and profit after tax, each from the latest Fiscal year
 *  that reports it. Read from the same financial history the Company's
 *  Financials page shows; nothing is computed. */

import type { Fact, History } from "@/lib/api/schema";
import { factFigure } from "@/lib/concepts";
import { type MoneyOptions, formatFiscalYear, formatMoney } from "@/lib/format";

/** Asked for together. Revenue is presented gross (RFOGRS) or net (RFONET). */
export const HEADLINE_CONCEPTS = ["RFOGRS", "RFONET", "PBTR", "PATR"];

const HEADLINES: { label: string; concepts: string[] }[] = [
  { label: "Revenue from operations", concepts: ["RFOGRS", "RFONET"] },
  { label: "Profit before tax", concepts: ["PBTR"] },
  { label: "Profit after tax", concepts: ["PATR"] },
];

export interface Headline {
  label: string;
  concept: string;
  /** "FY2025-26" */
  fiscalYear: string;
  fact: Fact;
}

/** When a Fiscal year ends, for ordering: "FY2025-26" -> 2026. */
const ending = (fy: string) => {
  const m = formatFiscalYear(fy).match(/^FY(\d{4})/);
  return m ? Number(m[1]) + 1 : -Infinity;
};

export function headlineFigures(history: History | undefined): Headline[] {
  if (!history) return [];
  return HEADLINES.flatMap(({ label, concepts }) => {
    const candidates = concepts.flatMap((concept) =>
      (history.rows.find((r) => r.concept === concept)?.cells ?? [])
        .filter((cell) => cell.fact && (cell.fact.value !== null || cell.fact.printed !== null))
        .map((cell) => ({ label, concept, fiscalYear: formatFiscalYear(cell.fiscal_year), fact: cell.fact! })),
    );
    // Newest year first; the order of `concepts` breaks a tie (sort is stable).
    candidates.sort((a, b) => ending(b.fiscalYear) - ending(a.fiscalYear));
    return candidates.slice(0, 1);
  });
}

/** A fact's amount in rupees, when it is a rupee amount with a known scale. */
export function rupeesOf(fact: Pick<Fact, "value" | "normalised" | "unit">): number | null {
  if (fact.unit.currency !== "INR") return null;
  if (fact.normalised !== null && fact.normalised !== "") {
    const n = Number(fact.normalised);
    return Number.isFinite(n) ? n : null;
  }
  const value = Number(fact.value);
  const scale = Number(fact.unit.scale);
  if (fact.value === null || fact.value === "" || !Number.isFinite(value) || !Number.isFinite(scale) || scale <= 0) return null;
  return value * scale;
}

/** The figure as the reader asked to see money ("₹2,55,324 Cr"); a figure
 *  that is not a rupee amount is shown as printed, with its own unit. */
export function headlineText(fact: Fact, options: MoneyOptions): string {
  const rupees = rupeesOf(fact);
  return rupees === null ? factFigure(fact) : formatMoney(rupees, options);
}
