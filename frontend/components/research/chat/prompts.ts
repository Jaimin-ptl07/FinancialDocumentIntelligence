/** Suggested questions for a new Conversation, and the Fiscal years a scope
 *  can be narrowed to.
 *
 *  The prompts are a small, fixed set written for Indian annual reports.
 *  Each one states the scope it sets; choosing one fills the composer and
 *  the scope, and sends nothing. */

import { formatFiscalYear } from "@/lib/format";
import type { ScopeContext } from "./ScopePicker";

const FISCAL_YEAR = /^FY(\d{4})-(\d{2})$/;

/** Fiscal years as the API takes them ("FY2025-26"), newest first, without
 *  repeats; anything that is not a Fiscal year is dropped. */
export function fiscalYearOptions(values: readonly (string | number | null | undefined)[]): string[] {
  const years = values
    .map((v) => {
      const raw = v === null || v === undefined ? "" : String(v).trim();
      // A bare year names the year the Fiscal year ends in.
      return formatFiscalYear(/^\d{4}$/.test(raw) ? `FY${raw}` : raw);
    })
    .filter((v) => FISCAL_YEAR.test(v));
  return [...new Set(years)].sort().reverse();
}

/** The `count` Fiscal years ending at the latest of `values`: what to offer
 *  when no Company is chosen, from the newest filing FDI holds. */
export function recentFiscalYears(values: readonly (string | number | null | undefined)[], count = 5): string[] {
  const [latest] = fiscalYearOptions(values);
  const match = latest?.match(FISCAL_YEAR);
  if (!match) return [];
  const start = Number(match[1]);
  return Array.from({ length: count }, (_, i) => `FY${start - i}-${String(start - i + 1).slice(-2)}`);
}

export interface SuggestedPrompt {
  id: string;
  title: string;
  /** The question put in the composer. */
  question: string;
  /** The Fiscal years and basis it sets. */
  context: ScopeContext;
  /** What choosing it does to the scope, in words. */
  sets: string;
  /** How many Companies the question needs in scope. */
  needsCompanies: number;
}

const range = (years: readonly string[]): string => {
  const sorted = [...years].sort();
  if (sorted.length === 0) return "";
  if (sorted.length === 1) return sorted[0];
  if (sorted.length === 2) return `${sorted[0]} and ${sorted[1]}`;
  return `${sorted[0]} to ${sorted[sorted.length - 1]}`;
};

/** The prompt set for the Fiscal years on file (`fiscalYears`, newest first). */
export function suggestedPrompts(fiscalYears: readonly string[]): SuggestedPrompt[] {
  const latest = fiscalYears.slice(0, 1);
  const two = fiscalYears.slice(0, 2);
  const three = fiscalYears.slice(0, 3);
  const sets = (years: readonly string[], rest: string[] = []) =>
    [years.length ? `Sets ${range(years)}` : "Keeps every fiscal year", ...rest].join(", ");
  return [
    {
      id: "revenue-growth",
      title: "Revenue growth over three years",
      question:
        "How has revenue from operations grown over the last three fiscal years, and what was the growth rate each year?",
      context: { fiscalYears: [...three], basis: null },
      sets: sets(three),
      needsCompanies: 0,
    },
    {
      id: "margin",
      title: "Margin movement",
      question:
        "How did the operating margin move in the latest fiscal year compared with the year before, and what does the Report say drove the change?",
      context: { fiscalYears: [...two], basis: null },
      sets: sets(two),
      needsCompanies: 0,
    },
    {
      id: "borrowings",
      title: "Borrowings and finance costs",
      question:
        "What were total borrowings and finance costs in the latest fiscal year, and how did they change from the year before?",
      context: { fiscalYears: [...two], basis: "consolidated" },
      sets: sets(two, ["consolidated"]),
      needsCompanies: 0,
    },
    {
      id: "segments",
      title: "Segment revenue",
      question: "What was the revenue of each reportable segment in the latest fiscal year?",
      context: { fiscalYears: [...latest], basis: "consolidated" },
      sets: sets(latest, ["consolidated"]),
      needsCompanies: 0,
    },
    {
      id: "compare",
      title: "Compare two companies",
      question:
        "Compare revenue from operations and profit after tax for the companies in scope in the latest fiscal year.",
      context: { fiscalYears: [...latest], basis: null },
      sets: sets(latest, ["for two companies you choose"]),
      needsCompanies: 2,
    },
  ];
}
