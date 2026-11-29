"use client";

/** The one Evidence panel (S9, #38): "show me where this came from",
 *  everywhere -- research answers, extraction review, financial history and
 *  Research-report preview all open Evidence here. It reuses the provenance
 *  viewer's PDF canvas and region ring; given an Evidence id it inspects it
 *  (S4's `/api/v1/evidence/{id}`) for its Report, page and regions, and
 *  draws the page with the region tethered. */

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useCallback, useMemo, useState } from "react";

import { pdfUrl } from "@/lib/api";
import type { Region } from "@/lib/api/schema";
import { inspectEvidence } from "@/lib/api/v1client";
import { type EvidenceTarget, pageOf, toCanvasRegions } from "@/lib/evidence";
import { PdfCanvas } from "@/components/viewer/PdfCanvas";

export type { EvidenceTarget } from "@/lib/evidence";

export function EvidencePanel({
  target,
  onClose,
  companyId,
}: {
  target: EvidenceTarget | null;
  onClose?: () => void;
  /** When known, the Report link goes to the Report under its Company. */
  companyId?: string | null;
}) {
  const inspected = useQuery({
    queryKey: ["evidence", target?.evidence_id],
    queryFn: () => inspectEvidence(target!.evidence_id!),
    enabled: Boolean(target?.evidence_id),
    staleTime: 5 * 60_000,
  });

  const evidence = inspected.data?.evidence;
  const docId = evidence?.doc_id ?? target?.doc_id ?? null;
  // Inspected regions are untyped JSON on EvidenceOut; their shape is the
  // stored bounding region (Region), read defensively by toCanvasRegions.
  const regions = useMemo(() => {
    const inspectedRegions = (evidence?.bounding_regions ?? []) as unknown as Region[];
    return inspectedRegions.length ? inspectedRegions : (target?.regions ?? []);
  }, [evidence, target]);
  const firstRegionPage = regions.map(pageOf).find((p): p is number => typeof p === "number");
  const startPage = evidence?.page ?? target?.page ?? firstRegionPage ?? 1;

  // Re-centre on the Evidence's own page whenever the target changes; the
  // Invitee may still page away from it.
  const [paging, setPaging] = useState<{ key: string; page: number } | null>(null);
  const key = `${target?.evidence_id}:${startPage}`;
  const page = paging?.key === key ? paging.page : startPage;
  const [pageCount, setPageCount] = useState<number | null>(null);
  const onPageCount = useCallback((n: number) => setPageCount(n), []);
  const canvasRegions = useMemo(() => toCanvasRegions(regions), [regions]);

  if (!target) {
    return (
      <div style={{ padding: "var(--sp-6)", color: "var(--ink-soft)", fontSize: "var(--text-sm)" }}>
        Choose a reference mark to see its Evidence on the page it came from.
      </div>
    );
  }

  const reportHref = docId
    ? companyId
      ? `/companies/${companyId}/reports/${docId}`
      : `/documents/${docId}`
    : null;

  return (
    <section aria-label="Evidence" className="flex flex-col" style={{ minHeight: 0, height: "100%" }}>
      <header
        style={{
          padding: "var(--sp-3) var(--sp-4)",
          borderBottom: "1px solid var(--rule-soft)",
          background: "var(--leaf)",
        }}
      >
        <div className="flex items-start justify-between" style={{ gap: "var(--sp-3)" }}>
          <div style={{ minWidth: 0 }}>
            <div className="eyebrow">Evidence</div>
            <div style={{ fontSize: "var(--text-sm)", fontWeight: 600, marginTop: "var(--sp-1)" }}>
              {target.label ?? evidence?.section ?? "Cited source"}
            </div>
            <div className="data" style={{ fontSize: "var(--text-2xs)", color: "var(--ink-soft)", marginTop: 2 }}>
              {[
                evidence?.doc_key ?? docId,
                evidence?.fiscal_year,
                evidence?.basis,
                startPage ? `p${startPage}` : null,
              ]
                .filter(Boolean)
                .join(" · ")}
            </div>
          </div>
          {onClose ? (
            <button type="button" className="btn" onClick={onClose} aria-label="Close the Evidence">
              Close
            </button>
          ) : null}
        </div>
        {evidence?.content ? (
          <blockquote
            style={{
              marginTop: "var(--sp-2)",
              paddingLeft: "var(--sp-3)",
              borderLeft: "2px solid var(--tether)",
              fontSize: "var(--text-xs)",
              color: "var(--ink-soft)",
              maxHeight: "6.5em",
              overflow: "auto",
              whiteSpace: "pre-wrap",
            }}
          >
            {evidence.content.length > 600 ? `${evidence.content.slice(0, 600)}…` : evidence.content}
          </blockquote>
        ) : null}
        {inspected.isError ? (
          <p role="alert" style={{ marginTop: "var(--sp-2)", fontSize: "var(--text-xs)" }}>
            This Evidence could not be inspected: {(inspected.error as Error).message}
          </p>
        ) : null}
        <div className="flex items-center" style={{ gap: "var(--sp-2)", marginTop: "var(--sp-2)" }}>
          <button
            type="button"
            className="btn"
            style={{ padding: "var(--sp-1) var(--sp-2)" }}
            disabled={page <= 1}
            onClick={() => setPaging({ key, page: Math.max(1, page - 1) })}
          >
            Previous page
          </button>
          <span className="data" style={{ fontSize: "var(--text-xs)" }} aria-live="polite">
            Page {page}
            {pageCount ? ` of ${pageCount}` : ""}
          </span>
          <button
            type="button"
            className="btn"
            style={{ padding: "var(--sp-1) var(--sp-2)" }}
            disabled={pageCount !== null && page >= pageCount}
            onClick={() => setPaging({ key, page: page + 1 })}
          >
            Next page
          </button>
          {page !== startPage ? (
            <button type="button" className="btn" style={{ padding: "var(--sp-1) var(--sp-2)" }}
              onClick={() => setPaging(null)}>
              Back to p{startPage}
            </button>
          ) : null}
          {reportHref ? (
            <Link href={reportHref} className="btn" style={{ padding: "var(--sp-1) var(--sp-2)", marginLeft: "auto" }}>
              Open the Report
            </Link>
          ) : null}
        </div>
      </header>
      <div className="flex-1 overflow-auto" style={{ padding: "var(--sp-4)", minHeight: 0 }}>
        {docId ? (
          <PdfCanvas url={pdfUrl(docId)} page={page} regions={canvasRegions} onPageCount={onPageCount} />
        ) : inspected.isPending ? (
          <p style={{ fontSize: "var(--text-sm)", color: "var(--ink-soft)" }}>Finding the page…</p>
        ) : (
          <p style={{ fontSize: "var(--text-sm)", color: "var(--ink-soft)" }}>
            This Evidence names no Report page to show.
          </p>
        )}
      </div>
    </section>
  );
}
