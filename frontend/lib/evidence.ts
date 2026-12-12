/** An Evidence target: what the one Evidence panel shows (S9, #38). */

import type { Region } from "./api/schema";
import type { BoundingRegionsView } from "./types";

/** What to show: an Evidence id, optionally with what the caller already
 *  knows of it (a citation carries its Report, page and regions), so the
 *  page can be drawn before the inspection answers. */
export interface EvidenceTarget {
  /** Null when only a page and regions are known (an Extracted value read
   *  before Evidence ids existed): the page is drawn, nothing is inspected. */
  evidence_id: string | null;
  doc_id?: string | null;
  page?: number | null;
  regions?: Region[] | null;
  /** A caption the caller has (e.g. "Revenue, FY2025-26"). */
  label?: string | null;
  /** The cited figure as printed ("2,67,021"), highlighted in the passage. */
  value?: string | null;
  /** The table cell a citation points at, when it names one. */
  row_label?: string | null;
  column_header?: string | null;
  table_index?: number | null;
}

export const pageOf = (r: Region) => r.page_number ?? r.pageNumber ?? null;

/** Regions as the canvas reads them. */
export function toCanvasRegions(regions: readonly Region[] | null | undefined): BoundingRegionsView {
  return {
    current: (regions ?? [])
      .filter((r) => Array.isArray(r.polygon) && r.polygon.length >= 4)
      .map((r) => ({ page_number: pageOf(r), polygon: r.polygon })),
    prior: [],
  };
}

