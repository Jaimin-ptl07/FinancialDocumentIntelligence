import type {
  DocumentListView,
  DocumentView,
  StagesView,
} from "./types";

import { API_BASE } from "./apiBase";
import { ApiError, authorizedFetch, problemOf } from "./auth";

export { API_BASE, ApiError };

/** Every failure surfaces the method, path, status, and the backend's own
 *  `detail` string. An error an analyst can act on beats a stack trace.
 *  Every call rides the session (lib/auth): bearer attached, one silent
 *  refresh on a 401. */
export async function request<T>(
  path: string,
  init?: RequestInit & { method?: string },
): Promise<T> {
  const method = init?.method ?? "GET";
  const response = await authorizedFetch(path, init);
  if (!response.ok) {
    const { detail, body } = await problemOf(response);
    throw new ApiError(`${method} ${path} failed (${response.status}): ${detail}`, response.status, body);
  }
  // An XBRL factsheet's job result is application/xml, not JSON.
  const type = response.headers.get("content-type") ?? "";
  const isText = type.includes("xml") || type.startsWith("text/");
  return (isText ? await response.text() : await response.json()) as T;
}

export const listDocuments = (limit = 50, offset = 0) =>
  request<DocumentListView>(`/documents?limit=${limit}&offset=${offset}`);

export const getDocument = (docId: string) =>
  request<DocumentView>(`/documents/${docId}`);

export const getStages = (docId: string) =>
  request<StagesView>(`/documents/${docId}/stages`);

export const getArtifact = (docId: string, stage: string) =>
  request<unknown>(`/documents/${docId}/artifacts/${stage}`);

// The Quality (/analytics) and Costing (/costing, /documents/{id}/cost)
// endpoints stay on the backend -- S10's spend caps read the same usage
// events -- but have no screen since #82, so no client here either.

/** The PDF is proxied through the API rather than served from a presigned
 *  MinIO URL, so the browser only ever talks to one origin and MinIO needs no
 *  CORS configuration of its own. */
export const pdfUrl = (docId: string) => `${API_BASE}/documents/${docId}/file`;
