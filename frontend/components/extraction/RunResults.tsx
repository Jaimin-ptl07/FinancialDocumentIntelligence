"use client";

/** One run's results (#87): Fields as rows, filings as columns. Each cell
 *  is a ValueCell -- confidence as ink density, a citation tether into the
 *  Evidence drawer, and review (accept / correct / reject) in place. A
 *  draft run's values are a dry run: shown, never reviewable, and the grid
 *  says why. Export downloads the run as CSV or XLSX. */

import { useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";

import type { ExtractionRun } from "@/lib/api/schema";
import { exportExtractionRun, getExtractionResults } from "@/lib/api/v1client";
import type { EvidenceTarget } from "@/lib/evidence";
import { DRAFT_REVIEW_BLOCKED, TERMINAL_RUN, runVersionLabel, statusOf, valueTarget } from "@/lib/extraction";
import { EvidencePanel } from "@/components/evidence/EvidencePanel";
import { Badge, Button, Drawer, Skeleton } from "@/components/ui";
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

  return (
    <section aria-label="Results">
      <div className="flex items-center justify-between" style={{ gap: "var(--sp-3)", flexWrap: "wrap", marginBottom: "var(--sp-2)" }}>
        <h2 className="eyebrow">
          Results of run <span className="data">{run.id.slice(0, 8)}</span> · {runVersionLabel(run)}
          {run.is_draft ? <>{" "}<Badge>Dry run</Badge></> : null}
        </h2>
        <div className="flex items-center" style={{ gap: "var(--sp-2)" }}>
          <label className="flex items-center" style={{ gap: "var(--sp-1)", fontSize: "var(--text-xs)" }}>
            <input type="checkbox" checked={onlyReview} onChange={(e) => setOnlyReview(e.target.checked)} />
            Only values waiting for review
          </label>
          <Button size="sm" disabled={exporting !== null} onClick={() => void download("csv")}>
            {exporting === "csv" ? "Exporting" : "Export CSV"}
          </Button>
          <Button size="sm" disabled={exporting !== null} onClick={() => void download("xlsx")}>
            {exporting === "xlsx" ? "Exporting" : "Export XLSX"}
          </Button>
        </div>
      </div>
      {blocked ? (
        <p role="note" className="sheet-flat" style={{ padding: "var(--sp-2) var(--sp-3)", fontSize: "var(--text-sm)", marginBottom: "var(--sp-2)" }}>
          {blocked}
        </p>
      ) : null}
      {companyId ? (
        <p style={{ fontSize: "var(--text-xs)", color: "var(--ink-soft)", marginBottom: "var(--sp-2)" }}>
          Showing only {companyName ?? "this Company"}&apos;s filings.{" "}
          {onShowAllCompanies ? (
            <button type="button" className="btn btn-sm" onClick={onShowAllCompanies}>Show every filing</button>
          ) : null}
        </p>
      ) : null}
      {exportError ? <p role="alert" style={{ fontSize: "var(--text-sm)" }}>{exportError}</p> : null}
      {results.isError ? <p role="alert">{(results.error as Error).message}</p> : null}
      {!table ? (results.isPending ? <Skeleton height="10rem" /> : null) : rows.length === 0 ? (
        <p style={{ color: "var(--ink-soft)", fontSize: "var(--text-sm)" }}>This run covers no filing to show here.</p>
      ) : (
        <div className="table-scroll sheet" style={{ maxHeight: "70vh" }}>
          <table className="ledger-table">
            <caption className="sr-only">Extracted values: Fields by filing</caption>
            <thead>
              <tr>
                <th scope="col">Field</th>
                {rows.map((r) => (
                  <th key={r.doc_id} scope="col" className="num">
                    {r.fiscal_year ?? "—"}
                    <div style={{ fontSize: "var(--text-2xs)", color: "var(--ink-soft)", fontWeight: 400 }}>{r.doc_key ?? r.doc_id.slice(0, 8)}</div>
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {columns.map((c) => (
                <tr key={c.field_id}>
                  <th scope="row" style={{ textTransform: "none", letterSpacing: 0, fontFamily: "inherit", fontSize: "var(--text-sm)", color: "var(--ink)" }}>
                    {c.name}
                    {c.tag ? <span className="data" style={{ fontSize: "var(--text-2xs)", color: "var(--ink-soft)", marginLeft: "var(--sp-1)" }}>{c.tag}</span> : null}
                  </th>
                  {rows.map((r) => {
                    const value = byCell.get(r.doc_id)?.get(c.field_id);
                    const label = `${c.name}, ${filingName(r)}`;
                    const target = value ? valueTarget(r.doc_id, value, label) : null;
                    return (
                      <td key={r.doc_id} className="num">
                        {value ? (
                          <ValueCell value={value} docId={r.doc_id} label={label} target={target}
                            active={evidence?.label === label} onOpen={setEvidence}
                            cacheKey={resultsKey(run.id)} reviewBlocked={blocked} reviewAll />
                        ) : (
                          <span style={{ color: "var(--ink-faint)" }}>…</span>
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
      <Drawer open={evidence !== null} onClose={() => setEvidence(null)} title="Evidence"
        description={evidence?.label}>
        <EvidencePanel target={evidence} companyId={companyId ?? null} />
      </Drawer>
    </section>
  );
}
