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
import { CHANGE, TERMINAL_RUN, formatValue, runOptionLabel, runVersionLabel, serverMessage } from "@/lib/extraction";
import { ErrorState, Select, SkeletonText, StatusPill } from "@/components/ui";
import { cn } from "@/components/ui/cn";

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
      <section aria-label="Compare runs" className="flex flex-col gap-1">
        <h2 className="text-base font-semibold text-fg">Compare runs</h2>
        <p className="max-w-prose text-sm text-fg-muted">
          Two finished runs are needed to compare. Run the draft (or the next version) on the same filings as an earlier run.
        </p>
      </section>
    );
  }

  const options = finished.map((r) => ({ value: r.id, label: runOptionLabel(r) }));
  const data = compared.data;
  const reports = new Map((data?.reports ?? []).map((r) => [r.doc_id, r]));
  const fields = (data?.fields ?? []).filter((f) => shows(f, filter));

  const head = "sticky top-0 z-10 border-b border-line bg-surface-1 px-3 py-2 text-left text-xs font-medium text-fg-muted";
  return (
    <section aria-label="Compare runs" className="flex min-w-0 flex-col gap-3">
      <h2 className="text-base font-semibold text-fg">Compare runs</h2>
      <div className="flex flex-wrap items-end gap-3">
        <div className="w-80 max-w-full">
          <Select label="Run A (baseline)" value={pair?.[0] ?? ""} options={options}
            onChange={(e) => setPicked([e.target.value, pair?.[1] ?? e.target.value])} />
        </div>
        <div className="w-80 max-w-full">
          <Select label="Run B" value={pair?.[1] ?? ""} options={options}
            onChange={(e) => setPicked([pair?.[0] ?? e.target.value, e.target.value])} />
        </div>
        <div className="w-48 max-w-full">
          <Select label="Show" value={filter} options={FILTERS} onChange={(e) => setFilter(e.target.value as Filter)} />
        </div>
      </div>
      {same ? <ErrorState compact title="Pick two different runs." /> : null}
      {compared.isError ? (
        <ErrorState title="The comparison did not load" error={serverMessage(compared.error)} onRetry={() => void compared.refetch()} retrying={compared.isFetching} />
      ) : null}
      {compared.isFetching && !data ? (
        <div aria-busy="true" className="rounded-lg border border-line bg-surface-1 p-4"><SkeletonText lines={4} /></div>
      ) : null}
      {data ? (
        <>
          <p role="status" aria-label="Comparison summary" className="flex flex-wrap items-center gap-x-2 gap-y-1 text-sm text-fg">
            <span className="font-medium">{runVersionLabel(data.run_a)} → {runVersionLabel(data.run_b)}</span>
            {data.run_b.is_draft || data.run_a.is_draft ? <StatusPill tone="warning">Dry run</StatusPill> : null}
            <span className="tabular text-fg-muted">
              {" · "}{data.totals.changed ?? 0} changed · {data.totals.new ?? 0} newly found · {data.totals.lost ?? 0} lost ·{" "}
              {data.totals.unchanged ?? 0} unchanged, over {data.reports.length} filing{data.reports.length === 1 ? "" : "s"} both covered.
              {data.reports_only_in_a.length || data.reports_only_in_b.length ? (
                <> ({data.reports_only_in_a.length} only in A, {data.reports_only_in_b.length} only in B: not compared)</>
              ) : null}
            </span>
          </p>
          {data.reports.length === 0 ? (
            <p className="text-sm text-fg-muted">These runs share no filing.</p>
          ) : (
            <div className="max-h-[calc(100dvh-var(--chrome-h))] overflow-auto rounded-lg border border-line bg-surface-1">
              <table className="w-full border-separate border-spacing-0 text-sm">
                <caption className="sr-only">Differences between the two runs, by Field and filing</caption>
                <thead>
                  <tr>
                    <th scope="col" className={head}>Field</th>
                    {data.reports.map((r) => (
                      <th key={r.doc_id} scope="col" className={head}>
                        <span className="tabular text-fg">{r.fiscal_year ?? "—"}</span> <span className="font-normal">{r.doc_key}</span>
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {fields.length === 0 ? (
                    <tr><td colSpan={data.reports.length + 1} className="px-3 py-4 text-fg-muted">No Field matches this filter.</td></tr>
                  ) : null}
                  {fields.map((f) => (
                    <tr key={f.key} data-testid={`compare-${f.tag ?? f.key}`} className="group/row">
                      <th scope="row" className="border-b border-line px-3 py-2 text-left align-top font-normal text-fg group-last/row:border-b-0">
                        {f.name}
                        {f.tag ? <span className="ml-2 font-mono text-xs text-fg-subtle">{f.tag}</span> : null}
                        <span className="block text-xs text-fg-muted">
                          {f.field_id_a === null ? "only in B" : f.field_id_b === null ? "only in A" : f.matched_by === "tag" ? "matched by tag" : null}
                        </span>
                      </th>
                      {f.cells.map((c) => {
                        const change = CHANGE[c.change] ?? { label: c.change, mark: "?" };
                        const report = reports.get(c.doc_id);
                        return (
                          <td key={c.doc_id} data-change={c.change}
                            aria-label={`${f.name}, ${report?.fiscal_year ?? c.doc_id}: ${change.label}`}
                            className="border-b border-line px-3 py-2 align-top group-last/row:border-b-0">
                            <span className={cn("inline-flex items-center gap-1 text-xs font-medium", CHANGE_TONE[c.change] ?? "text-fg-muted")}>
                              <span aria-hidden="true" className="font-mono">{change.mark}</span>{change.label}
                            </span>
                            <span className="tabular block text-fg">
                              {c.change === "unchanged"
                                ? formatValue(c.b?.value ?? c.a?.value ?? null)
                                : `${formatValue(c.a?.value ?? null)} → ${formatValue(c.b?.value ?? null)}`}
                            </span>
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

/** The sign carries the meaning; the tone repeats it. */
const CHANGE_TONE: Record<string, string> = {
  changed: "text-warning",
  new: "text-positive",
  lost: "text-negative",
  unchanged: "text-fg-subtle",
};
