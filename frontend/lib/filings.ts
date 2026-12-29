/** A Company's filings (UX2, #83): grouping its Reports by Fiscal year, and
 *  the small rules the Create company and Add filing forms check before
 *  asking the backend (which checks them again). Pure, so they are tested
 *  without a page. */

import type { CompanyReport, ExistingReport } from "./api/schema";
import { ApiError } from "./auth";

/** The report types an Invitee may upload as. Mirrors the backend's
 *  `fdi.modules.companies.services.reports.REPORT_TYPES`; the backend refuses anything else. */
export const REPORT_TYPES = [{ value: "annual_report", label: "Annual report" }] as const;
export type ReportType = (typeof REPORT_TYPES)[number]["value"];

export const reportTypeLabel = (type: string | null | undefined) =>
  REPORT_TYPES.find((t) => t.value === type)?.label ?? type ?? "—";

/** A CIN: L or U, five digits (industry), two letters (state), four digits
 *  (year), three letters (ownership), six digits (registration). */
const CIN = /^[LU]\d{5}[A-Z]{2}\d{4}[A-Z]{3}\d{6}$/;

export const normalizeCin = (cin: string) => cin.replace(/\s+/g, "").toUpperCase();
export const isValidCin = (cin: string) => CIN.test(normalizeCin(cin));

/** "FY2024-25" for any of "FY2024-25", "2024-25", "FY 2024-2025", "fy24-25";
 *  null for anything that is not one April–March year. */
export function fiscalYearLabel(input: string): string | null {
  const m = input.trim().match(/^(?:fy\s*)?(\d{2}|\d{4})\s*[-–/]\s*(\d{2}|\d{4})$/i);
  if (!m) return null;
  const start = m[1].length === 2 ? 2000 + Number(m[1]) : Number(m[1]);
  const end = Number(m[2]);
  const follows = m[2].length === 2 ? end === (start + 1) % 100 : end === start + 1;
  if (!follows) return null;
  return `FY${start}-${String((start + 1) % 100).padStart(2, "0")}`;
}

/** A Fiscal year read off a filename, to pre-fill the Add filing form:
 *  "RIL_AR_2024-25.pdf" or "fy2024-25" -> FY2024-25; "annual-report-2025.pdf"
 *  (one year, taken as the year the Fiscal year ends) -> FY2024-25. Null when
 *  the name says nothing usable. The Invitee can always change it. */
export function guessFiscalYear(filename: string): string | null {
  const name = filename.replace(/\.[a-z0-9]+$/i, "");
  const span = name.match(/(?:^|[^0-9])((?:19|20)\d{2})\s*[-–_]\s*((?:19|20)?\d{2})(?![0-9])/);
  if (span) {
    const label = fiscalYearLabel(`${span[1]}-${span[2]}`);
    if (label) return label;
  }
  const fy = name.match(/fy\s*[-_]?\s*(\d{2})(?![0-9])/i);
  if (fy) {
    const end = 2000 + Number(fy[1]);
    return fiscalYearLabel(`${end - 1}-${end}`);
  }
  const years = [...name.matchAll(/(?:^|[^0-9])((?:19|20)\d{2})(?![0-9])/g)].map((y) => Number(y[1]));
  if (years.length === 1) return fiscalYearLabel(`${years[0] - 1}-${years[0]}`);
  return null;
}

export interface FiscalYearGroup {
  /** Null: Reports whose Fiscal year is not known yet. */
  fiscalYear: string | null;
  reports: CompanyReport[];
}

/** The Company's Reports grouped by Fiscal year, newest first, Reports with
 *  no year yet last -- the order the backend lists them in is kept within a
 *  group. */
export function groupByFiscalYear(reports: readonly CompanyReport[]): FiscalYearGroup[] {
  const groups = new Map<string | null, CompanyReport[]>();
  for (const r of reports) {
    const key = r.fiscal_year ?? null;
    groups.set(key, [...(groups.get(key) ?? []), r]);
  }
  const ending = (fy: string | null) => (fy ? Number(fy.slice(2, 6)) : -Infinity);
  return [...groups.entries()]
    .map(([fiscalYear, list]) => ({ fiscalYear, reports: list }))
    .sort((a, b) => ending(b.fiscalYear) - ending(a.fiscalYear));
}

/** Is the Report still being read (so its row is worth polling)? */
export const isReading = (r: Pick<CompanyReport, "processing_status">) => r.processing_status === "processing";

/** A Report an Invitee must look at: its Company or Fiscal year is not
 *  settled. */
export const needsConfirmation = (r: CompanyReport) => r.link_status === "awaiting_confirmation";

/** The Report a refused upload or correction would have replaced (#183): the
 *  backend asks for it to be named before it does. Null for any other error. */
export function existingReportOf(error: unknown): ExistingReport | null {
  if (!(error instanceof ApiError) || error.status !== 409) return null;
  const problem = error.problem as { existing_report?: ExistingReport } | undefined;
  return problem?.existing_report?.doc_id ? problem.existing_report : null;
}

export const existingReportName = (r: ExistingReport) => r.filename ?? r.doc_id;
