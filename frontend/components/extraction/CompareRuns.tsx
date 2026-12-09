"use client";

/** Compare two runs of this schema (#87): typically vN against vN+1, or the
 *  latest published run against a draft dry run, over the same filings.
 *  Per Field: what changed, what is newly found and what was lost, so a
 *  schema edit is judged by its effect. Fields match across versions by
 *  their stable Field id, else by a unique tag (`fdi.modules.extraction.domain.compare`). */

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import type { ComparedField, ExtractionRun } from "@/lib/api/schema";
import { compareExtractionRuns } from "@/lib/api/v1client";
import { CHANGE, TERMINAL_RUN, formatValue, runOptionLabel, runVersionLabel } from "@/lib/extraction";
import { Badge, Select, Skeleton } from "@/components/ui";

type Filter = "differences" | "changed" | "new" | "lost" | "all";

const FILTERS: { value: Filter; label: string }[] = [
  { value: "differences", label: "Every difference" },
  { value: "changed", label: "Changed" },
  { value: "new", label: "Newly found" },
  { value: "lost", label: "Lost" },
  { value: "all", label: "All Fields" },
];

/** The pair a comparison starts on: the selected run as B, and as A the
 *  newest earlier finished run of another version (or the draft). */
export function defaultPair(runs: readonly ExtractionRun[], selected: string | null): [string, string] | null {
  const done = runs.filter((r) => TERMINAL_RUN.has(r.status));
  const b = done.find((r) => r.id === selected) ?? done[0];
  if (!b) return null;
  const label = runVersionLabel(b);
  const older = done.filter((r) => r.id !== b.id && new Date(r.created_at) <= new Date(b.created_at));
  const a = older.find((r) => runVersionLabel(r) !== label) ?? older[0] ?? done.find((r) => r.id !== b.id);
  return a ? [a.id, b.id] : null;
}

function shows(field: ComparedField, filter: Filter): boolean {
  if (filter === "all") return true;
  if (filter === "differences") return field.cells.some((c) => c.change !== "unchanged");
  return field.cells.some((c) => c.change === filter);
}

export function CompareRuns({ runs, selected }: { runs: ExtractionRun[]; selected: string | null }) {
  const finished = runs.filter((r) => TERMINAL_RUN.has(r.status));
  const initial = defaultPair(runs, selected);
  const [picked, setPicked] = useState<[string, string] | null>(null);
  const [filter, setFilter] = useState<Filter>("differences");
  const pair = picked ?? initial;
  const same = pair !== null && pair[0] === pair[1];
  const compared = useQuery({
    queryKey: ["extraction-compare", pair?.[0], pair?.[1]],
    queryFn: () => compareExtractionRuns(pair![0], pair![1]),
    enabled: pair !== null && !same,
  });

  if (finished.length < 2) {
    return (
      <section aria-label="Compare runs">
        <h2 className="eyebrow">Compare runs</h2>
        <p style={{ fontSize: "var(--text-sm)", color: "var(--ink-soft)" }}>
          Two finished runs are needed to compare. Run the draft (or the next version) on the same filings as an earlier run.
        </p>
      </section>
    );
  }

  const options = finished.map((r) => ({ value: r.id, label: runOptionLabel(r) }));
  const data = compared.data;
  const reports = new Map((data?.reports ?? []).map((r) => [r.doc_id, r]));
  const fields = (data?.fields ?? []).filter((f) => shows(f, filter));

  return (
    <section aria-label="Compare runs">
      <h2 className="eyebrow">Compare runs</h2>
      <div className="flex items-end" style={{ gap: "var(--sp-3)", flexWrap: "wrap", marginTop: "var(--sp-2)" }}>
        <div style={{ minWidth: "18rem" }}>
          <Select label="Run A (baseline)" value={pair?.[0] ?? ""} options={options}
            onChange={(e) => setPicked([e.target.value, pair?.[1] ?? e.target.value])} />
        </div>
        <div style={{ minWidth: "18rem" }}>
          <Select label="Run B" value={pair?.[1] ?? ""} options={options}
            onChange={(e) => setPicked([pair?.[0] ?? e.target.value, e.target.value])} />
        </div>
        <div style={{ minWidth: "12rem" }}>
          <Select label="Show" value={filter} options={FILTERS} onChange={(e) => setFilter(e.target.value as Filter)} />
        </div>
      </div>
      {same ? <p role="alert" style={{ fontSize: "var(--text-sm)" }}>Pick two different runs.</p> : null}
      {compared.isError ? <p role="alert">{(compared.error as Error).message}</p> : null}
      {compared.isFetching && !data ? <Skeleton height="6rem" /> : null}
      {data ? (
        <>
          <p role="status" aria-label="Comparison summary" style={{ fontSize: "var(--text-sm)", margin: "var(--sp-2) 0" }}>
            {runVersionLabel(data.run_a)} → {runVersionLabel(data.run_b)}
            {data.run_b.is_draft || data.run_a.is_draft ? <>{" "}<Badge>Dry run</Badge></> : null}
            {" · "}{data.totals.changed ?? 0} changed · {data.totals.new ?? 0} newly found · {data.totals.lost ?? 0} lost ·{" "}
            {data.totals.unchanged ?? 0} unchanged, over {data.reports.length} filing{data.reports.length === 1 ? "" : "s"} both covered.
            {data.reports_only_in_a.length || data.reports_only_in_b.length ? (
              <span style={{ color: "var(--ink-soft)" }}>
                {" "}({data.reports_only_in_a.length} only in A, {data.reports_only_in_b.length} only in B: not compared)
              </span>
            ) : null}
          </p>
          {data.reports.length === 0 ? (
            <p style={{ fontSize: "var(--text-sm)", color: "var(--ink-soft)" }}>These runs share no filing.</p>
          ) : (
            <div className="table-scroll sheet" style={{ maxHeight: "60vh" }}>
              <table className="ledger-table">
                <caption className="sr-only">Differences between the two runs, by Field and filing</caption>
                <thead>
                  <tr>
                    <th scope="col">Field</th>
                    {data.reports.map((r) => (
                      <th key={r.doc_id} scope="col">{r.fiscal_year ?? "—"} <span style={{ fontWeight: 400, color: "var(--ink-soft)" }}>{r.doc_key}</span></th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {fields.length === 0 ? (
                    <tr><td colSpan={data.reports.length + 1} style={{ color: "var(--ink-soft)" }}>No Field matches this filter.</td></tr>
                  ) : null}
                  {fields.map((f) => (
                    <tr key={f.key} data-testid={`compare-${f.tag ?? f.key}`}>
                      <th scope="row" style={{ textTransform: "none", letterSpacing: 0, fontFamily: "inherit", fontSize: "var(--text-sm)", color: "var(--ink)" }}>
                        {f.name}
                        {f.tag ? <span className="data" style={{ fontSize: "var(--text-2xs)", color: "var(--ink-soft)", marginLeft: "var(--sp-1)" }}>{f.tag}</span> : null}
                        <div style={{ fontSize: "var(--text-2xs)", color: "var(--ink-soft)", fontWeight: 400 }}>
                          {f.field_id_a === null ? "only in B" : f.field_id_b === null ? "only in A" : f.matched_by === "tag" ? "matched by tag" : null}
                        </div>
                      </th>
                      {f.cells.map((c) => {
                        const change = CHANGE[c.change] ?? { label: c.change, mark: "?" };
                        const report = reports.get(c.doc_id);
                        return (
                          <td key={c.doc_id} data-change={c.change}
                            aria-label={`${f.name}, ${report?.fiscal_year ?? c.doc_id}: ${change.label}`}>
                            <span className="ui-status" data-state="neutral">
                              <span aria-hidden="true">{change.mark}</span>{change.label}
                            </span>
                            <div className="data" style={{ fontSize: "var(--text-xs)" }}>
                              {c.change === "unchanged"
                                ? formatValue(c.b?.value ?? c.a?.value ?? null)
                                : `${formatValue(c.a?.value ?? null)} → ${formatValue(c.b?.value ?? null)}`}
                            </div>
                          </td>
                        );
                      })}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </>
      ) : null}
    </section>
  );
}
