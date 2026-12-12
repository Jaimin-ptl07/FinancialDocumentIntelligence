"use client";

/** What the Companies list has to look up per row, because the list endpoint
 *  does not carry it: a Company's exchange codes (`/identifiers`) and how far
 *  its filings have been read (`/reports`). Each is asked for once a row is
 *  on screen, a few at a time, and kept for five minutes; the query keys are
 *  the Company page's own, so opening a Company finds them already loaded. */

import { type RefCallback, useCallback, useState, useSyncExternalStore } from "react";

import type { CompanyReport, CompanySummary, Identifier } from "@/lib/api/schema";
import { listCompanyReports, listIdentifiers } from "@/lib/api/v1client";
import type { ExtractionState } from "@/components/ui/StatusPill";

const STALE = 5 * 60_000;
const POLL_WHILE_READING = 10_000;

/** Runs at most `max` of the given calls at once; the rest wait their turn. */
export function limiter(max: number) {
  let active = 0;
  const waiting: (() => void)[] = [];
  return function run<T>(call: () => Promise<T>): Promise<T> {
    return new Promise<T>((resolve, reject) => {
      const start = () => {
        active += 1;
        call()
          .then(resolve, reject)
          .finally(() => {
            active -= 1;
            waiting.shift()?.();
          });
      };
      if (active < max) start();
      else waiting.push(start);
    });
  };
}

const queued = limiter(6);

export const reportsQuery = (companyId: string) => ({
  queryKey: ["company-reports", companyId] as const,
  queryFn: () => queued(() => listCompanyReports(companyId)),
  staleTime: STALE,
  refetchInterval: (query: { state: { data?: { reports: CompanyReport[] } } }) =>
    (query.state.data?.reports ?? []).some((r) => r.processing_status === "processing") ? POLL_WHILE_READING : false,
});

export const identifiersQuery = (companyId: string) => ({
  queryKey: ["identifiers", companyId] as const,
  queryFn: () => queued(() => listIdentifiers(companyId)),
  staleTime: STALE,
});

/** An error in the reader's terms: the server's own sentence, without the
 *  client's "GET /path failed (503):" in front of it. */
export function plainError(error: unknown): string | null {
  if (!(error instanceof Error)) return typeof error === "string" ? error : null;
  return error.message.replace(/^[A-Z]+ \S+ failed \(\d+\):\s*/, "");
}

// ------------------------------------------------------------- extraction

export interface Extraction {
  state: ExtractionState;
  total: number;
  ready: number;
  reading: number;
  failed: number;
  /** One sentence for the pill's tooltip. */
  detail: string;
}

const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

/** How one filing reads in a list. */
export function reportState(report: Pick<CompanyReport, "processing_status">): ExtractionState {
  if (report.processing_status === "ready") return "extracted";
  if (report.processing_status === "failed") return "failed";
  return "in_progress";
}

/** A Company's extraction status, from its filings: failed if any failed,
 *  else in progress if any is still being read, else extracted; "not
 *  started" when it has no filings. */
export function extractionOf(reports: readonly CompanyReport[]): Extraction {
  const total = reports.length;
  const ready = reports.filter((r) => reportState(r) === "extracted").length;
  const failed = reports.filter((r) => reportState(r) === "failed").length;
  const reading = total - ready - failed;
  if (total === 0) return { state: "not_started", total, ready, reading, failed, detail: "No filings uploaded yet" };
  const parts = [`${ready} of ${plural(total, "filing")} extracted`];
  if (reading) parts.push(`${reading} in progress`);
  if (failed) {
    const stage = reports.find((r) => r.failed_stage)?.failed_stage;
    parts.push(stage ? `${failed} failed (at ${stage.replace(/_/g, " ")})` : `${failed} failed`);
  }
  const state: ExtractionState = failed ? "failed" : reading ? "in_progress" : "extracted";
  return { state, total, ready, reading, failed, detail: parts.join(", ") };
}

/** A Company with no filings needs no lookup: nothing has started. */
export const knownWithoutLookup = (company: Pick<CompanySummary, "report_count">) => company.report_count === 0;

export const EXTRACTION_LABELS: Record<ExtractionState, string> = {
  extracted: "Extracted",
  in_progress: "In progress",
  failed: "Failed",
  not_started: "Not started",
};

export const isExtractionState = (value: string | null): value is ExtractionState =>
  value !== null && value in EXTRACTION_LABELS;

// ------------------------------------------------------------ identifiers

export interface Listing {
  /** "NSE", "BSE", "ISIN". */
  label: string;
  value: string;
}

const LISTING_ORDER: [type: string, label: string][] = [
  ["nse_symbol", "NSE"],
  ["bse_code", "BSE"],
  ["isin", "ISIN"],
];

/** The exchange codes among a Company's identifiers, NSE first. */
export function listingsOf(identifiers: readonly Identifier[]): Listing[] {
  return LISTING_ORDER.flatMap(([type, label]) =>
    identifiers.filter((i) => i.type === type).map((i) => ({ label, value: i.value })),
  );
}

export const aliasesOf = (identifiers: readonly Identifier[]) =>
  identifiers.filter((i) => i.type === "alias").map((i) => i.value);

// -------------------------------------------------------------- visibility

const NARROW = "(max-width: 1279px)";

function watchNarrow(onChange: () => void) {
  const query = window.matchMedia(NARROW);
  query.addEventListener("change", onChange);
  return () => query.removeEventListener("change", onChange);
}

/** Whether the window is narrower than the layout's full width (1280px):
 *  the table then starts without its widest optional column. */
export function useNarrowWindow(): boolean {
  return useSyncExternalStore(watchNarrow, () => window.matchMedia(NARROW).matches, () => false);
}

/** True once the element has come near the viewport, and from then on. Where
 *  the browser cannot tell (no IntersectionObserver), everything counts as
 *  seen. */
export function useSeen<T extends Element>(): [RefCallback<T>, boolean] {
  const [seen, setSeen] = useState(() => typeof IntersectionObserver === "undefined");
  const ref = useCallback((node: T | null) => {
    if (!node || typeof IntersectionObserver === "undefined") return;
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting)) {
          setSeen(true);
          observer.disconnect();
        }
      },
      { rootMargin: "240px" },
    );
    observer.observe(node);
    return () => observer.disconnect();
  }, []);
  return [ref, seen];
}
