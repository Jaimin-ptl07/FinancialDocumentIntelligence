/** A small comparison table out of an answer's verified figure Claims.
 *
 *  Built only from what the Claims themselves carry -- concept, Company,
 *  Fiscal year, basis, unit and value -- never from the prose. A table is
 *  made when at least two verified figure Claims state the SAME concept, in
 *  the same unit and basis, for different Companies or Fiscal years. A Claim
 *  missing any of those, or two Claims that disagree about one cell, makes
 *  no table: the prose stands alone. */

import type { Claim } from "./api/schema";
import { KEY_CONCEPTS } from "./concepts";
import { formatFiscalYear } from "./format";

export interface ComparisonCell {
  /** The verified Claim's number, as the answer's marks use it. */
  n: number;
  /** The value as the Claim prints it. */
  value: string;
  /** The value as a number, for the bar; null when it does not parse. */
  amount: number | null;
}

export interface ComparisonTable {
  key: string;
  concept: string;
  /** A readable name for the concept, when FDI has one. */
  label: string | null;
  unit: string | null;
  basis: string | null;
  companies: string[];
  fiscalYears: string[];
  /** `${company}|${fiscalYear}` -> the cell. */
  cells: Record<string, ComparisonCell>;
}

export const cellKey = (companyId: string, fiscalYear: string) => `${companyId}|${fiscalYear}`;

const amountOf = (value: string): number | null => {
  const negative = /^\s*\(.*\)\s*$/.test(value) || /^\s*[-−]/.test(value);
  const digits = value.replace(/[^\d.]/g, "");
  if (!digits) return null;
  const n = Number(digits);
  return Number.isFinite(n) ? (negative ? -n : n) : null;
};

const CONCEPT_LABELS = new Map(KEY_CONCEPTS.map((c) => [c.tag, c.label]));

export function comparisonTables(numbered: readonly { n: number; claim: Claim }[]): ComparisonTable[] {
  const groups = new Map<string, { n: number; claim: Claim }[]>();
  for (const entry of numbered) {
    const c = entry.claim;
    if (c.status !== "verified" || c.kind !== "figure") continue;
    if (!c.concept || !c.value || !c.company_id || !c.fiscal_year) continue;
    const key = [c.concept, c.unit ?? "", c.basis ?? ""].join("|");
    groups.set(key, [...(groups.get(key) ?? []), entry]);
  }

  const tables: ComparisonTable[] = [];
  for (const [key, entries] of groups) {
    const cells: Record<string, ComparisonCell> = {};
    let conflict = false;
    for (const { n, claim } of entries) {
      const at = cellKey(claim.company_id!, formatFiscalYear(claim.fiscal_year));
      const cell = { n, value: claim.value!, amount: amountOf(claim.value!) };
      if (cells[at] && cells[at].value !== cell.value) conflict = true;
      cells[at] ??= cell;
    }
    if (conflict || Object.keys(cells).length < 2) continue;
    const first = entries[0].claim;
    tables.push({
      key,
      concept: first.concept!,
      label: CONCEPT_LABELS.get(first.concept!) ?? null,
      unit: first.unit,
      basis: first.basis,
      companies: [...new Set(entries.map((e) => e.claim.company_id!))],
      fiscalYears: [...new Set(entries.map((e) => formatFiscalYear(e.claim.fiscal_year)))].sort(),
      cells,
    });
  }
  return tables;
}
