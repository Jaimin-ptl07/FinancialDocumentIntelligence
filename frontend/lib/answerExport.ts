/** An answer taken out of the app: as Markdown with its numbered sources,
 *  and its verified figure Claims as CSV. Both are built in the browser from
 *  the stored message -- nothing is asked of the server. */

import type { Citation, Claim } from "./api/schema";

export interface NumberedClaim {
  n: number;
  claim: Claim;
  citations: Citation[];
}

const where = (c: Citation): string =>
  [
    c.doc_key,
    c.fiscal_year,
    c.basis,
    c.page != null ? `page ${c.page}` : null,
    [c.row_label, c.column_header].filter(Boolean).join(", ") || c.section,
  ]
    .filter(Boolean)
    .join(", ");

/** The answer's text, then "Sources": each verified Claim under the number
 *  its marks use, with where it was found. */
export function answerMarkdown(text: string, numbered: readonly NumberedClaim[]): string {
  if (numbered.length === 0) return text.trim();
  const sources = numbered.map(({ n, claim, citations }) => {
    const found = citations.map(where).filter(Boolean).join("; ");
    return `${n}. ${claim.text}${found ? ` (${found})` : ""}`;
  });
  return `${text.trim()}\n\n## Sources\n\n${sources.join("\n")}\n`;
}

const cell = (value: unknown): string => {
  const text = value === null || value === undefined ? "" : String(value);
  return /[",\n\r]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
};

export const CSV_COLUMNS = [
  "Source",
  "Claim",
  "Concept",
  "Company",
  "Fiscal year",
  "Basis",
  "Value",
  "Unit",
  "Report",
  "Page",
  "Row",
  "Column",
] as const;

/** One row per verified figure Claim, with its first cited source. */
export function claimsCsv(numbered: readonly NumberedClaim[], companyName: (id: string | null) => string | null): string {
  const rows = numbered
    .filter(({ claim }) => claim.kind === "figure")
    .map(({ n, claim, citations }) => {
      const c = citations[0];
      return [
        n,
        claim.text,
        claim.concept ?? claim.metric,
        companyName(claim.company_id) ?? claim.company_id,
        claim.fiscal_year,
        claim.basis,
        claim.value,
        claim.unit,
        c?.doc_key,
        c?.page,
        c?.row_label,
        c?.column_header,
      ];
    });
  return [CSV_COLUMNS, ...rows].map((r) => r.map(cell).join(",")).join("\r\n") + "\r\n";
}

export const hasFigureClaims = (numbered: readonly NumberedClaim[]) =>
  numbered.some(({ claim }) => claim.kind === "figure");

/** Save text as a file from the browser. */
export function downloadText(filename: string, text: string, type: string) {
  const url = URL.createObjectURL(new Blob([text], { type }));
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}

/** A file name out of a question: "tcs-operating-margin". */
export function fileStem(text: string, fallback = "answer"): string {
  const stem = text
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 60)
    .replace(/-+$/, "");
  return stem || fallback;
}
