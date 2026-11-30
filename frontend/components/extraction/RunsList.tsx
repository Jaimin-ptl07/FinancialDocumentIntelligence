"use client";

/** This schema's Extraction runs (#87): what each ran (a version, or the
 *  draft as a dry run), over how many filings, how far it has got, who
 *  started it, how long it took, and what it found -- filled, missing and
 *  low-confidence Fields. Polled every 2 s while any run is still going
 *  (there is no run stream to reuse; ADR-0023). */

import { useQuery } from "@tanstack/react-query";

import type { ExtractionRun } from "@/lib/api/schema";
import { listExtractionRuns } from "@/lib/api/v1client";
import { TERMINAL_RUN, formatDuration, runVersionLabel } from "@/lib/extraction";
import { Badge, Button, StatusMark, Table, type Column, type UiState } from "@/components/ui";

export const runsKey = (schemaId: string) => ["extraction-runs", schemaId] as const;

const STATE: Record<string, UiState> = {
  queued: "running",
  running: "running",
  succeeded: "verified",
  partial: "failed",
  failed: "failed",
};

export function useSchemaRuns(schemaId: string) {
  return useQuery({
    queryKey: runsKey(schemaId),
    queryFn: () => listExtractionRuns({ schema_id: schemaId, limit: 50 }),
    refetchInterval: (q) => (q.state.data?.runs.some((r) => !TERMINAL_RUN.has(r.status)) ? 2_000 : false),
  });
}

function RunStatus({ run }: { run: ExtractionRun }) {
  const { reports, reports_done } = run.summary;
  const live = !TERMINAL_RUN.has(run.status);
  const word = run.status === "partial" ? "Partly failed" : run.status[0].toUpperCase() + run.status.slice(1);
  return (
    <span className="flex items-center" style={{ gap: "var(--sp-2)" }}>
      <StatusMark state={STATE[run.status] ?? "neutral"} label={word} />
      {live ? (
        <span className="data" style={{ fontSize: "var(--text-2xs)", color: "var(--ink-soft)" }}>
          <progress value={reports_done} max={Math.max(reports, 1)} aria-label={`Progress of run ${run.id.slice(0, 8)}`}
            style={{ width: "4rem", verticalAlign: "middle" }} />{" "}
          {reports_done}/{reports} filings
        </span>
      ) : null}
    </span>
  );
}

export function RunsList({
  schemaId,
  selected,
  onSelect,
}: {
  schemaId: string;
  selected: string | null;
  onSelect: (runId: string) => void;
}) {
  const runs = useSchemaRuns(schemaId);
  const rows = runs.data?.runs ?? [];

  const columns: Column<ExtractionRun>[] = [
    {
      key: "id",
      header: "Run",
      cell: (r) => (
        <Button size="sm" variant={r.id === selected ? "primary" : "ghost"} aria-pressed={r.id === selected}
          aria-label={`Show results of run ${r.id.slice(0, 8)}`} onClick={() => onSelect(r.id)}>
          <span className="data">{r.id.slice(0, 8)}</span>
        </Button>
      ),
    },
    {
      key: "version",
      header: "Version",
      cell: (r) => (r.is_draft ? <Badge title="A dry run of the draft: never FDI's values">{runVersionLabel(r)}</Badge> : runVersionLabel(r)),
    },
    { key: "scope", header: "Scope", cell: (r) => `${r.reports.length} filing${r.reports.length === 1 ? "" : "s"}` },
    { key: "status", header: "Status", cell: (r) => <RunStatus run={r} /> },
    { key: "by", header: "Started by", cell: (r) => r.started_by_email ?? "you" },
    {
      key: "started",
      header: "Started",
      sortValue: (r) => new Date(r.created_at),
      cell: (r) => new Date(r.created_at).toLocaleString("en-IN", { dateStyle: "medium", timeStyle: "short" }),
    },
    { key: "duration", header: "Duration", numeric: true, cell: (r) => formatDuration(r.duration_seconds) },
    { key: "filled", header: "Filled", numeric: true, cell: (r) => r.summary.filled },
    { key: "missing", header: "Missing", numeric: true, cell: (r) => r.summary.missing },
    { key: "low", header: "Low confidence", numeric: true, cell: (r) => r.summary.low_confidence },
  ];

  return (
    <section aria-label="Runs">
      <h2 className="eyebrow" style={{ marginBottom: "var(--sp-2)" }}>Runs of this schema</h2>
      {runs.isError ? <p role="alert">{(runs.error as Error).message}</p> : null}
      <Table caption="Extraction runs of this schema" columns={columns} rows={rows} rowKey={(r) => r.id}
        loading={runs.isPending} maxHeight="22rem"
        empty="No run yet. Pick filings above and start one." />
    </section>
  );
}
