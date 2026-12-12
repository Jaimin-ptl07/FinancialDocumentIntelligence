"use client";

/** The one Evidence panel (S9, #38; restyled for ADR-0028): "show me where
 *  this came from", everywhere -- research answers, extraction review,
 *  financial history and Research-report preview all open Evidence here.
 *
 *  For the selected source it shows, top to bottom: what was cited; the
 *  Company, Report, Fiscal year, page and table cell; the passage with the
 *  cited value highlighted; and the Report's page with the region ringed
 *  (the provenance viewer's PDF canvas). Given an Evidence id it inspects it
 *  (`/api/v1/evidence/{id}`); what the caller already knows is drawn at
 *  once. */

import { useQuery } from "@tanstack/react-query";
import { ChevronLeft, ChevronRight, ExternalLink, FileSearch, X } from "lucide-react";
import Link from "next/link";
import { type ReactNode, useCallback, useMemo, useState } from "react";

import { pdfUrl } from "@/lib/api";
import type { Region } from "@/lib/api/schema";
import { getCompany, inspectEvidence } from "@/lib/api/v1client";
import { type EvidenceTarget, pageOf, toCanvasRegions } from "@/lib/evidence";
import { formatFiscalYear } from "@/lib/format";
import { PdfCanvas } from "@/components/viewer/PdfCanvas";
import { Button, ErrorState, IconButton, Skeleton, buttonClass } from "@/components/ui";

export type { EvidenceTarget } from "@/lib/evidence";

const INDIAN = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 2 });

/** The passage with the first occurrence of the cited value marked. */
export function highlightValue(content: string, candidates: readonly (string | null | undefined)[]): ReactNode {
  for (const candidate of candidates) {
    const needle = candidate?.trim();
    if (!needle || needle.length < 2) continue;
    const at = content.indexOf(needle);
    if (at < 0) continue;
    return (
      <>
        {content.slice(0, at)}
        <mark className="rounded-sm bg-accent-subtle px-0.5 font-medium text-fg">{needle}</mark>
        {content.slice(at + needle.length)}
      </>
    );
  }
  return content;
}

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
  const ownerId = companyId ?? evidence?.company_id ?? null;
  // The Company's name is read from the cache only: the screens that open
  // Evidence have already loaded the Company they are about.
  const company = useQuery({
    queryKey: ["company", ownerId],
    queryFn: () => getCompany(ownerId!),
    enabled: false,
  });
  // Inspected regions are untyped JSON on EvidenceOut; their shape is the
  // stored bounding region (Region), read defensively by toCanvasRegions.
  const regions = useMemo(() => {
    const inspectedRegions = (evidence?.bounding_regions ?? []) as unknown as Region[];
    return inspectedRegions.length ? inspectedRegions : (target?.regions ?? []);
  }, [evidence, target]);
  const firstRegionPage = regions.map(pageOf).find((p): p is number => typeof p === "number");
  const startPage = evidence?.page ?? target?.page ?? firstRegionPage ?? 1;

  // Re-centre on the Evidence's own page whenever the target changes; the
  // reader may still page away from it.
  const [paging, setPaging] = useState<{ key: string; page: number } | null>(null);
  const key = `${target?.evidence_id}:${startPage}`;
  const page = paging?.key === key ? paging.page : startPage;
  const [pageCount, setPageCount] = useState<number | null>(null);
  const onPageCount = useCallback((n: number) => setPageCount(n), []);
  const canvasRegions = useMemo(() => toCanvasRegions(regions), [regions]);

  if (!target) {
    return (
      <div className="flex h-full flex-col items-center justify-center gap-3 p-8 text-center">
        <span className="flex size-10 items-center justify-center rounded-full bg-surface-2 text-fg-muted">
          <FileSearch aria-hidden="true" className="size-5" />
        </span>
        <p className="text-base font-semibold text-fg">No source selected</p>
        <p className="max-w-xs text-sm text-fg-muted">
          Select a citation to see the page it came from, with the cited value highlighted.
        </p>
      </div>
    );
  }

  const reportPath = docId ? (ownerId ? `/companies/${ownerId}/reports/${docId}` : `/documents/${docId}`) : null;
  const reportHref = reportPath ? `${reportPath}?page=${startPage}` : null;

  const fiscalYear = evidence?.fiscal_year ? formatFiscalYear(evidence.fiscal_year) : null;
  const tableIndex = target.table_index ?? evidence?.table_index ?? null;
  const cell = [target.row_label, target.column_header].filter(Boolean).join(", ");
  const facts: [string, ReactNode][] = [
    ["Company", company.data?.name ?? null],
    ["Report", evidence?.doc_key ?? null],
    ["Fiscal year", fiscalYear ? [fiscalYear, evidence?.basis].filter(Boolean).join(", ") : null],
    ["Page", startPage ? <span className="tabular">{startPage}</span> : null],
    ["Table cell", cell ? (tableIndex != null ? `${cell} (table ${tableIndex})` : cell) : null],
    ["Section", evidence?.section ?? null],
  ];
  const shown = facts.filter(([, value]) => value !== null && value !== "");

  return (
    <section aria-label="Evidence" className="flex h-full min-h-0 flex-col bg-surface-1">
      <header className="flex flex-col gap-3 border-b border-line p-4">
        <div className="flex items-start justify-between gap-3">
          <h3 className="line-clamp-3 min-w-0 text-sm font-semibold text-fg">
            {target.label ?? evidence?.section ?? "Cited source"}
          </h3>
          {onClose ? (
            <IconButton label="Close the Evidence" size="sm" onClick={onClose}>
              <X aria-hidden="true" className="size-4" />
            </IconButton>
          ) : null}
        </div>
        <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-1 text-sm">
          {shown.map(([name, value]) => (
            <div key={name} className="contents">
              <dt className="text-fg-muted">{name}</dt>
              <dd className="min-w-0 break-words text-fg">{value}</dd>
            </div>
          ))}
        </dl>
        {evidence?.content ? (
          <blockquote tabIndex={0} className="focus-ring max-h-32 overflow-auto whitespace-pre-wrap rounded-md border border-line bg-surface-2 px-3 py-2 text-sm text-fg-muted">
            {highlightValue(evidence.content.length > 600 ? `${evidence.content.slice(0, 600)}…` : evidence.content, [
              target.value,
              evidence.value != null ? INDIAN.format(evidence.value) : null,
              evidence.value != null ? String(evidence.value) : null,
            ])}
          </blockquote>
        ) : inspected.isPending && target.evidence_id ? (
          <div aria-busy="true" className="flex flex-col gap-2">
            <Skeleton width="80%" />
            <Skeleton width="55%" />
          </div>
        ) : null}
        {inspected.isError ? (
          <ErrorState
            compact
            title="This source could not be inspected"
            error={inspected.error}
            onRetry={() => void inspected.refetch()}
          />
        ) : null}
      </header>
      <div className="flex items-center gap-1 border-b border-line px-3 py-2">
        <IconButton
          label="Previous page"
          size="sm"
          disabled={page <= 1}
          onClick={() => setPaging({ key, page: Math.max(1, page - 1) })}
        >
          <ChevronLeft aria-hidden="true" className="size-4" />
        </IconButton>
        <span className="tabular px-1 text-xs text-fg-muted" aria-live="polite">
          Page {page}
          {pageCount ? ` of ${pageCount}` : ""}
        </span>
        <IconButton
          label="Next page"
          size="sm"
          disabled={pageCount !== null && page >= pageCount}
          onClick={() => setPaging({ key, page: page + 1 })}
        >
          <ChevronRight aria-hidden="true" className="size-4" />
        </IconButton>
        {page !== startPage ? (
          <Button size="sm" variant="ghost" onClick={() => setPaging(null)}>
            Back to p{startPage}
          </Button>
        ) : null}
        {reportHref ? (
          <Link href={reportHref} className={buttonClass("secondary", "sm", "ml-auto")}>
            <ExternalLink aria-hidden="true" className="size-3.5" />
            Open report
          </Link>
        ) : null}
      </div>
      <div role="region" aria-label="Report page" tabIndex={0} className="focus-ring min-h-0 flex-1 overflow-auto bg-surface-2 p-2">
        {docId ? (
          // The canvas fits the width of its parent, so that parent carries no
          // padding: the page and its highlight then stay inside the pane.
          <div className="w-full">
            <PdfCanvas url={pdfUrl(docId)} page={page} regions={canvasRegions} onPageCount={onPageCount} />
          </div>
        ) : inspected.isPending ? (
          <div aria-busy="true" className="p-2">
            <span className="sr-only">Finding the page</span>
            <Skeleton height="24rem" />
          </div>
        ) : (
          <p className="p-2 text-sm text-fg-muted">This source names no Report page to show.</p>
        )}
      </div>
    </section>
  );
}
