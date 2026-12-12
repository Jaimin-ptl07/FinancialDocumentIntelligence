"use client";

/** A small comparison out of an answer's verified figure Claims
 *  (lib/comparison): the same concept across Companies or Fiscal years.
 *  Every cell is a citation chip, so each figure still opens its source.
 *  With one dimension it is a list with a bar per row; with two, a grid.
 *  Figures are shown as the Claims print them, with the unit in the caption. */

import { type ComparisonTable as Table, cellKey } from "@/lib/comparison";
import { CitationChip } from "../CitationMark";

const TH = "bg-surface-2 px-3 py-2 text-xs font-medium text-fg-muted";
const TD = "border-t border-line px-3 py-2";

export function ComparisonTable({
  table,
  companyName,
  activeNumbers,
  onOpen,
}: {
  table: Table;
  companyName: (id: string) => string;
  /** The Claim numbers whose Evidence is open in the panel. */
  activeNumbers?: ReadonlySet<number>;
  onOpen: (n: number) => void;
}) {
  const name = table.label ?? table.concept;
  const caption = [name, table.unit, table.basis].filter(Boolean).join(", ");
  const chip = (company: string, year: string) => {
    const cell = table.cells[cellKey(company, year)];
    if (!cell) return <span className="text-fg-subtle">Not stated</span>;
    return <CitationChip n={cell.n} figure={cell.value} active={activeNumbers?.has(cell.n)} onOpen={() => onOpen(cell.n)} />;
  };

  const grid = table.companies.length > 1 && table.fiscalYears.length > 1;
  // One dimension varies: a row per Company (or per Fiscal year) with a bar.
  const byCompany = table.companies.length > 1;
  const rows = byCompany
    ? table.companies.map((c) => ({ key: c, label: companyName(c), company: c, year: table.fiscalYears[0] }))
    : table.fiscalYears.map((y) => ({ key: y, label: y, company: table.companies[0], year: y }));
  const amounts = rows.map((r) => table.cells[cellKey(r.company, r.year)]?.amount ?? null);
  const max = Math.max(...amounts.map((a) => a ?? 0));
  const bars = !grid && max > 0 && amounts.every((a) => a !== null && a >= 0);

  return (
    <figure aria-label={`Comparison: ${caption}`} className="overflow-x-auto rounded-md border border-line bg-surface-1">
      <table className="w-full border-collapse text-sm">
        <caption className="border-b border-line px-3 py-2 text-left text-sm font-medium text-fg">
          {table.label ?? <span className="font-mono">{table.concept}</span>}
          <span className="font-normal text-fg-muted">
            {[table.unit, table.basis, grid || byCompany ? null : companyName(table.companies[0]), byCompany && !grid ? table.fiscalYears[0] : null]
              .filter(Boolean)
              .map((part) => `, ${part}`)
              .join("")}
          </span>
        </caption>
        {grid ? (
          <>
            <thead>
              <tr>
                <th scope="col" className={`${TH} text-left`}>
                  Company
                </th>
                {table.fiscalYears.map((y) => (
                  <th key={y} scope="col" className={`${TH} tabular text-right`}>
                    {y}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {table.companies.map((c) => (
                <tr key={c}>
                  <th scope="row" className={`${TD} text-left font-normal text-fg`}>
                    {companyName(c)}
                  </th>
                  {table.fiscalYears.map((y) => (
                    <td key={y} className={`${TD} text-right`}>
                      {chip(c, y)}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </>
        ) : (
          <>
            <thead>
              <tr>
                <th scope="col" className={`${TH} text-left`}>
                  {byCompany ? "Company" : "Fiscal year"}
                </th>
                <th scope="col" className={`${TH} text-right`}>
                  Value
                </th>
                {bars ? <th aria-hidden="true" className={`${TH} w-2/5`} /> : null}
              </tr>
            </thead>
            <tbody>
              {rows.map((r, i) => (
                <tr key={r.key}>
                  <th scope="row" className={`${TD} tabular text-left font-normal text-fg`}>
                    {r.label}
                  </th>
                  <td className={`${TD} text-right`}>{chip(r.company, r.year)}</td>
                  {bars ? (
                    <td aria-hidden="true" className={TD}>
                      <svg viewBox="0 0 100 6" preserveAspectRatio="none" className="block h-1.5 w-full">
                        <rect width="100" height="6" rx="1" className="fill-surface-2" />
                        <rect width={((amounts[i] ?? 0) / max) * 100} height="6" rx="1" className="fill-fg-subtle" />
                      </svg>
                    </td>
                  ) : null}
                </tr>
              ))}
            </tbody>
          </>
        )}
      </table>
    </figure>
  );
}
