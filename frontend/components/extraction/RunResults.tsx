"use client";

/** One run's results (#87): Fields as rows, filings as columns. Each cell
 *  is a ValueCell -- confidence as ink density, a citation tether into the
 *  Evidence drawer, and review (accept / correct / reject) in place. A
 *  draft run's values are a dry run: shown, never reviewable, and the grid
 *  says why. Export downloads the run as CSV or XLSX. */

import { useQuery } from "@tanstack/react-query";
import { Download } from "lucide-react";
import { useMemo, useState } from "react";

import type { ExtractionRun } from "@/lib/api/schema";
import { exportExtractionRun, getExtractionResults } from "@/lib/api/v1client";
import type { EvidenceTarget } from "@/lib/evidence";
import { DRAFT_REVIEW_BLOCKED, TERMINAL_RUN, runVersionLabel, statusOf, valueTarget, serverMessage } from "@/lib/extraction";
import { EvidencePanel } from "@/components/evidence/EvidencePanel";
import { Button, EmptyState, ErrorState, Sheet, SkeletonText, StatusPill } from "@/components/ui";
import { Check } from "@/components/schemas/controls";
import { ValueCell } from "./ValueCell";

export const resultsKey = (runId: string) => ["extraction-results", runId] as const;

export function RunResults({
  run,
  companyId,
  companyName,
  onShowAllCompanies,
}: {
  run: ExtractionRun;
  /** Show only this Company's filings (the link from a Company page). */
  companyId?: string | null;
  companyName?: string | null;
  onShowAllCompanies?: () => void;
}) {
  const live = !TERMINAL_RUN.has(run.status);
  const results = useQuery({
    queryKey: [...resultsKey(run.id), live ? "live" : "done"],
    queryFn: () => getExtractionResults(run.id),
    refetchInterval: live ? 4_000 : false,
  });
  const [evidence, setEvidence] = useState<EvidenceTarget | null>(null);
  const [onlyReview, setOnlyReview] = useState(false);
  const [exporting, setExporting] = useState<string | null>(null);
  const [exportError, setExportError] = useState<string | null>(null);
  const table = results.data;
  const rows = useMemo(
    () => (table?.rows ?? []).filter((r) => !companyId || r.company_id === companyId),
    [table, companyId],
  );
  const byCell = useMemo(() => {
    const map = new Map<string, Map<string, (typeof rows)[number]["values"][number]>>();
    for (const r of rows) map.set(r.doc_id, new Map(r.values.map((v) => [v.field_id, v])));
    return map;
  }, [rows]);
  const columns = (table?.columns ?? []).filter(
    (c) => !onlyReview || rows.some((r) => statusOf(byCell.get(r.doc_id)?.get(c.field_id)?.status ?? "").review),
  );
  const blocked = run.is_draft ? DRAFT_REVIEW_BLOCKED : null;
  // A filing's name in a cell's label: its Fiscal year, plus its document
  // key when two filings share the year (two Companies, or two versions).
  const years = rows.map((r) => r.fiscal_year);
  const filingName = (r: (typeof rows)[number]) =>
    r.fiscal_year && years.filter((y) => y === r.fiscal_year).length === 1
      ? r.fiscal_year
      : [r.fiscal_year, r.doc_key ?? r.doc_id.slice(0, 8)].filter(Boolean).join(" ");

  const download = async (format: "csv" | "xlsx") => {
    setExporting(format);
    setExportError(null);
    try {
      const out = await exportExtractionRun(run.id, format);
      const url = URL.createObjectURL(out.blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = out.filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    } catch (err) {
      setExportError((err as Error).message);
    } finally {
      setExporting(null);
    }
  };

  const head = "sticky top-0 z-10 border-b border-line bg-surface-1 px-3 py-2 text-xs font-medium text-fg-muted";
  return (
    <section aria-label="Results" className="flex min-w-0 flex-col gap-2">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="flex flex-wrap items-center gap-2 text-base font-semibold text-fg">
          <span>
            Results of run <span className="font-mono text-sm">{run.id.slice(0, 8)}</span>
          </span>
          <StatusPill>{runVersionLabel(run)}</StatusPill>
          {run.is_draft ? <StatusPill tone="warning">Dry run</StatusPill> : null}
        </h2>
        <div className="flex flex-wrap items-center gap-3">
          <Check className="text-xs" checked={onlyReview} onChange={(e) => setOnlyReview(e.target.checked)}>
            Only values waiting for review
          </Check>
          <Button size="sm" disabled={exporting !== null} onClick={() => void download("csv")}>
            <Download aria-hidden="true" className="size-3.5" />
            {exporting === "csv" ? "Exporting" : "Export CSV"}
          </Button>
          <Button size="sm" disabled={exporting !== null} onClick={() => void download("xlsx")}>
            <Download aria-hidden="true" className="size-3.5" />
            {exporting === "xlsx" ? "Exporting" : "Export XLSX"}
          </Button>
        </div>
      </div>
      {blocked ? (
        <p role="note" className="rounded-md border border-line bg-surface-2 px-3 py-2 text-sm text-fg-muted">
          {blocked}
        </p>
      ) : null}
      {companyId ? (
        <p className="flex flex-wrap items-center gap-2 text-xs text-fg-muted">
          Showing only {companyName ?? "this Company"}&apos;s filings.
          {onShowAllCompanies ? (
            <Button size="sm" variant="ghost" onClick={onShowAllCompanies}>Show every filing</Button>
          ) : null}
        </p>
      ) : null}
      {exportError ? <ErrorState compact title="The export did not download" error={serverMessage(exportError)} /> : null}
      {results.isError ? (
        <ErrorState title="The results did not load" error={serverMessage(results.error)} onRetry={() => void results.refetch()} retrying={results.isFetching} />
      ) : null}
      {!table ? (
        results.isPending ? (
          <div aria-busy="true" className="rounded-lg border border-line bg-surface-1 p-4">
            <span className="sr-only">Loading the results</span>
            <SkeletonText lines={5} />
          </div>
        ) : null
      ) : rows.length === 0 ? (
        <EmptyState title="Nothing to show here" description="This run covers no filing to show here."
          action={companyId && onShowAllCompanies ? <Button onClick={onShowAllCompanies}>Show every filing</Button> : undefined} />
      ) : (
        <div className="max-h-[calc(100dvh-var(--chrome-h))] overflow-auto rounded-lg border border-line bg-surface-1">
          <table className="w-full border-separate border-spacing-0 text-sm">
            <caption className="sr-only">Extracted values: Fields by filing</caption>
            <thead>
              <tr>
                <th scope="col" className={`${head} left-0 z-20 text-left`}>Field</th>
                {rows.map((r) => (
                  <th key={r.doc_id} scope="col" className={`${head} text-right`}>
                    <span className="tabular block text-fg">{r.fiscal_year ?? "—"}</span>
                    <span className="block font-normal">{r.doc_key ?? r.doc_id.slice(0, 8)}</span>
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {columns.length === 0 ? (
                <tr><td colSpan={rows.length + 1} className="px-3 py-4 text-fg-muted">No value is waiting for review.</td></tr>
              ) : null}
              {columns.map((c) => (
                <tr key={c.field_id} className="group/row hover:bg-surface-2">
                  <th scope="row" className="sticky left-0 border-b border-line bg-surface-1 px-3 py-2 text-left align-top font-normal text-fg group-last/row:border-b-0 group-hover/row:bg-surface-2">
                    {c.name}
                    {c.tag ? <span className="ml-2 font-mono text-xs text-fg-subtle">{c.tag}</span> : null}
                  </th>
                  {rows.map((r) => {
                    const value = byCell.get(r.doc_id)?.get(c.field_id);
                    const label = `${c.name}, ${filingName(r)}`;
                    const target = value ? valueTarget(r.doc_id, value, label) : null;
                    return (
                      <td key={r.doc_id} className="border-b border-line px-3 py-2 text-right align-top group-last/row:border-b-0">
                        {value ? (
                          <ValueCell value={value} docId={r.doc_id} label={label} target={target}
                            active={evidence?.label === label} onOpen={setEvidence}
                            cacheKey={resultsKey(run.id)} reviewBlocked={blocked} reviewAll />
                        ) : (
                          <span className="text-fg-subtle" title="Not read yet">…</span>
                        )}
                      </td>
                    );
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <Sheet open={evidence !== null} onClose={() => setEvidence(null)} title="Evidence" description={evidence?.label}>
        <EvidencePanel target={evidence} companyId={companyId ?? null} />
      </Sheet>
    </section>
  );
}
