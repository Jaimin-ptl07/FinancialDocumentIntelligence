/** Extracted values, read for the screen (S9, #38). */

import type { ExtractedValue, ExtractionSchemaSummary, Region, ResultTable } from "./api/schema";
import type { EvidenceTarget } from "./evidence";

/** A value's status (`fdi.core.extracted_values.value_status`). */
export const VALUE_STATUS: Record<string, { label: string; review: boolean; read: boolean }> = {
  extracted: { label: "Read", review: false, read: true },
  derived: { label: "Derived", review: false, read: true },
  accepted: { label: "Accepted", review: false, read: true },
  corrected: { label: "Corrected", review: false, read: true },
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
