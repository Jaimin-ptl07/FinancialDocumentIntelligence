"use client";

/** What the Companies list has to look up per row, because the list endpoint
 *  does not carry it: a Company's exchange codes (`/identifiers`) and how far
 *  its filings have been read (`/reports`). Each is asked for once a row is
 *  on screen, a few at a time, and kept for five minutes; the query keys are
 *  the Company page's own, so opening a Company finds them already loaded. */

import { type RefCallback, useCallback, useState, useSyncExternalStore } from "react";

import { companyReportsKey, pollReports } from "@/components/companies/companyReports";
import type { CompanyReport, CompanySummary, Identifier } from "@/lib/api/schema";
import { listCompanyReports, listIdentifiers } from "@/lib/api/v1client";
import { isMoving, neverStarted } from "@/lib/processing";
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
  queryKey: companyReportsKey(companyId),
  queryFn: () => queued(() => listCompanyReports(companyId)),
  staleTime: STALE,
  refetchInterval: pollReports(POLL_WHILE_READING),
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

/** How one filing reads in a list. One whose earlier results are in use stays
 *  extracted while it is updated. */
export function reportState({ processing: p }: Pick<CompanyReport, "processing">): ExtractionState {
  if (p.state === "stopped") return "failed";
  if (neverStarted(p)) return "not_started";
  return isMoving(p) && !p.updating ? "in_progress" : "extracted";
}

/** A Company's extraction status, from its filings: failed if any stopped,
 *  else in progress if any is being read for the first time, else extracted
 *  if any is; "not started" when nothing has begun. */
export function extractionOf(reports: readonly CompanyReport[]): Extraction {
  const total = reports.length;
  const count = (state: ExtractionState) => reports.filter((r) => reportState(r) === state).length;
  const ready = count("extracted");
  const failed = count("failed");
  const reading = count("in_progress");
  const idle = count("not_started");
  const gaps = reports.filter((r) => r.processing.state === "with_gaps").length;
  if (total === 0) return { state: "not_started", total, ready, reading, failed, detail: "No filings uploaded yet" };
  const parts = [`${ready} of ${plural(total, "filing")} extracted`];
  if (reading) parts.push(`${reading} in progress`);
  if (failed) parts.push(`${failed} failed`);
  if (gaps) parts.push(`${gaps} with gaps`);
  if (idle) parts.push(`${idle} not started`);
  const state: ExtractionState = failed ? "failed" : reading ? "in_progress" : ready ? "extracted" : "not_started";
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
