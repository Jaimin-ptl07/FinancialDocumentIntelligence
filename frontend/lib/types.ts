/** Mirrors backend/src/fdi/api/schemas.py. Field names stay identical to the
 *  Pydantic views — there is no camelCase translation layer, so a drift
 *  between the two files is visible rather than laundered. */

export type StageStatus = "queued" | "running" | "done" | "failed";

export interface DocumentView {
  id: string;
  checksum: string | null;
  filename: string | null;
  byte_size: number | null;
  doc_key: string | null;
  version: number | null;
  content_type: string | null;
}

/** `GET /documents` list-all: the latest version of each doc_key. `stage_counts`
 *  is a {status: count} summary over the latest run per stage name, so the
 *  filings index does not have to fire one request per row. */
export interface DocumentSummaryView extends DocumentView {
  stage_counts: Record<string, number>;
}

export interface DocumentListView {
  documents: DocumentSummaryView[];
  total: number;
  limit: number;
  offset: number;
}

export interface DocumentVersionsView {
  versions: DocumentView[];
}

export interface StageView {
  name: string;
  status: StageStatus;
  error: string | null;
}

export interface StagesView {
  stages: StageView[];
}

/** Azure Document Intelligence geometry: `polygon` is eight numbers — four
 *  (x, y) corners in INCHES, not pixels. */
export interface BoundingRegion {
  page_number: number | null;
  polygon: number[];
}

export interface BoundingRegionsView {
  current: BoundingRegion[];
  prior: BoundingRegion[];
}

export interface ExtractSourceView {
  page: number | null;
  snippet: string | null;
  evidence_ids: string[];
  /** Split by period — `current` is always a list (possibly a whole-table/
   *  whole-section fallback box); `prior` is `[]` for a non-dual-period
   *  field or when no prior-column cell was found. */
  bounding_regions: BoundingRegionsView;
}

export interface ExtractFieldView {
  field_name: string;
  value: unknown;
  source: ExtractSourceView;
  confidence: number;
}

export interface ExtractDocumentView {
  doc_key: string;
  doc_id: string;
  module: string | null;
  field_count: number;
  fields: ExtractFieldView[];
}

