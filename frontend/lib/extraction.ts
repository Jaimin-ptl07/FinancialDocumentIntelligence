/** Extracted values, read for the screen (S9, #38). */

import type { CompanyReport, ExtractedValue, ExtractionRun, ExtractionSchemaSummary, Region, ResultTable } from "./api/schema";
import type { EvidenceTarget } from "./evidence";

/** A value's status (`fdi.modules.extraction.domain.values.value_status`). */
export const VALUE_STATUS: Record<string, { label: string; review: boolean; read: boolean }> = {
  extracted: { label: "Read", review: false, read: true },
  derived: { label: "Derived", review: false, read: true },
  accepted: { label: "Accepted", review: false, read: true },
  corrected: { label: "Corrected", review: false, read: true },
  rejected: { label: "Rejected", review: false, read: false },
  needs_review: { label: "Needs review", review: true, read: true },
  not_found: { label: "Not in the Report", review: false, read: true },
  failed: { label: "Failed", review: true, read: false },
  not_extracted: { label: "Not extracted", review: false, read: false },
};

export const statusOf = (status: string) =>
  VALUE_STATUS[status] ?? { label: status.replace(/_/g, " "), review: false, read: false };

/** How much of a Report a schema has read: Fields with a value read (or
 *  derived, or reviewed), and how many wait for review. */
export function completeness(table: ResultTable) {
  let total = 0;
  let read = 0;
  let review = 0;
  for (const row of table.rows) {
    for (const v of row.values) {
      total++;
      const s = statusOf(v.status);
      if (s.read) read++;
      if (s.review) review++;
    }
  }
  return { total, read, review };
}

interface Provenance {
  page?: number | null;
  snippet?: string | null;
  evidence_ids?: string[];
  bounding_regions?: { current?: Region[]; prior?: Region[] } | Region[];
}

/** Where a value was read: its Report page and regions, for the Evidence
 *  panel. The provenance is what the extractor stored with the read
 *  (`source`: page, snippet, evidence ids, bounding regions). */
export function valueTarget(docId: string, value: ExtractedValue, label: string): EvidenceTarget | null {
  const p = (value.provenance ?? {}) as Provenance;
  const regions = Array.isArray(p.bounding_regions)
    ? p.bounding_regions
    : (p.bounding_regions?.current ?? []);
  if (!p.page && regions.length === 0) return null;
  return {
    evidence_id: null,
    doc_id: docId,
    page: p.page ?? null,
    regions,
    label,
  };
}

/** Values that are rendered as a number take the ledger's Indian grouping. */
export function formatValue(value: unknown): string {
  if (value === null || value === undefined || value === "") return "—";
  if (typeof value === "number") return new Intl.NumberFormat("en-IN", { maximumFractionDigits: 2 }).format(value);
  if (typeof value === "object" && value !== null && "current" in value) {
    const v = value as { current: unknown; prior?: unknown };
    return v.prior !== undefined && v.prior !== null
      ? `${formatValue(v.current)} (prior ${formatValue(v.prior)})`
      : formatValue(v.current);
  }
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

/** The schema an overview counts completeness against: the Invitee's own
 *  newest, else FDI's standard one. */
export function defaultSchema(schemas: readonly ExtractionSchemaSummary[]) {
  const published = schemas.filter((s) => s.latest_version !== null);
  return (
    published.find((s) => s.owned_by_me) ?? published.find((s) => s.is_standard) ?? published[0] ?? null
  );
}

// -- Extraction runs from the schema screen (#87) ---------------------------

export const TERMINAL_RUN = new Set(["succeeded", "partial", "failed"]);

/** What a run ran: `v3`, or the draft (a dry run, never authoritative). */
export function runVersionLabel(run: Pick<ExtractionRun, "is_draft" | "version" | "draft_revision">): string {
  if (run.is_draft) return run.draft_revision !== null ? `Draft (rev ${run.draft_revision})` : "Draft";
  return run.version !== null ? `v${run.version}` : "—";
}

/** A run named for a picker: its version, when it started, its scope. */
export function runOptionLabel(run: ExtractionRun): string {
  const when = new Date(run.created_at).toLocaleString("en-IN", { dateStyle: "medium", timeStyle: "short" });
  const n = run.reports.length;
  return `${runVersionLabel(run)} · ${when} · ${n} filing${n === 1 ? "" : "s"}`;
}

/** Seconds as a short duration: `42 s`, `3 min 5 s`, `1 h 2 min`. */
export function formatDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined) return "—";
  const s = Math.round(seconds);
  if (s < 60) return `${s} s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m} min${s % 60 ? ` ${s % 60} s` : ""}`;
  return `${Math.floor(m / 60)} h${m % 60 ? ` ${m % 60} min` : ""}`;
}

/** Filings of one Company grouped by Fiscal year, newest year first; a
 *  filing with no year yet is grouped last. Only filings ready to extract
 *  from (`processing_status: ready`) are offered. */
export function filingsByYear(reports: readonly CompanyReport[]): { year: string; reports: CompanyReport[] }[] {
  const ready = reports.filter((r) => r.processing_status === "ready");
  const groups = new Map<string, CompanyReport[]>();
  for (const r of ready) {
    const year = r.fiscal_year ?? "Fiscal year not known";
    groups.set(year, [...(groups.get(year) ?? []), r]);
  }
  return [...groups.entries()]
    .sort(([a], [b]) => (a.startsWith("FY") === b.startsWith("FY") ? b.localeCompare(a) : a.startsWith("FY") ? -1 : 1))
    .map(([year, rs]) => ({ year, reports: rs }));
}

/** How a compared cell changed (`fdi.modules.extraction.domain.compare`). */
export const CHANGE: Record<string, { label: string; mark: string }> = {
  changed: { label: "Changed", mark: "≠" },
  new: { label: "Newly found", mark: "+" },
  lost: { label: "Lost", mark: "−" },
  unchanged: { label: "Unchanged", mark: "=" },
};

/** Why a draft run's values cannot be reviewed: they are a dry run. */
export const DRAFT_REVIEW_BLOCKED =
  "This run read the draft, which is a dry run: its values are never used as FDI's values, so they cannot be accepted, corrected or rejected. Publish the draft and run the published version to review them.";

/** Where a Company's extraction results live now (#87): the Extraction tab
 *  of the schema an overview counts against (the Invitee's own newest, else
 *  FDI's standard one), narrowed to the Company. `/schemas` when there is
 *  no published schema yet. */
export function companyExtractionHref(schemas: readonly ExtractionSchemaSummary[], companyId: string): string {
  const schema = defaultSchema(schemas);
  if (!schema) return "/schemas";
  return `/schemas/${encodeURIComponent(schema.id)}?tab=extraction&company=${encodeURIComponent(companyId)}`;
}
