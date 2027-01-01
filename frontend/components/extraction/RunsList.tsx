"use client";

/** This schema's Extraction runs (#87): what each ran (a version, or the
 *  draft as a dry run), how far it has got, who started it, how long it
 *  took, and what it found -- filled, missing and low-confidence Fields.
 *  Polled every 2 s while any run is still going (there is no run stream to
 *  reuse; ADR-0023).
 *
 *  A run that failed, wholly or partly, opens in place to say what went
 *  wrong in the server's own words, filing by filing, and offers **Retry**:
 *  a new run that reads only what this one failed to read. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronDown, ChevronRight, RotateCw } from "lucide-react";
import { useState } from "react";

import type { ExtractionRun } from "@/lib/api/schema";
import { getExtractionResults, listExtractionRuns, retryExtraction } from "@/lib/api/v1client";
import {
  TERMINAL_RUN,
  canRetryRun,
  formatDuration,
  runFailure,
  runProgress,
  runStatus,
  runVersionLabel,
  serverMessage,
} from "@/lib/extraction";
import { formatDateTime, formatRelative } from "@/lib/format";
import { useSendOnce } from "@/lib/sendOnce";
import { Button, type DataColumn, DataTable, EmptyState, StatusPill, useToast } from "@/components/ui";
import { cn } from "@/components/ui/cn";

export const runsKey = (schemaId: string) => ["extraction-runs", schemaId] as const;

const short = (runId: string) => runId.slice(0, 8);

export function useSchemaRuns(schemaId: string) {
  return useQuery({
    queryKey: runsKey(schemaId),
    queryFn: () => listExtractionRuns({ schema_id: schemaId, limit: 50 }),
    refetchInterval: (q) => (q.state.data?.runs.some((r) => !TERMINAL_RUN.has(r.status)) ? 2_000 : false),
  });
}

function RunProgress({ run }: { run: ExtractionRun }) {
  const { done, total } = runProgress(run);
  return (
    <div className="flex items-center gap-2">
      <progress
        className="run-progress"
        data-state={run.status}
        value={done}
        max={Math.max(total, 1)}
        aria-label={`Progress of run ${short(run.id)}`}
      />
      <span className="tabular shrink-0 whitespace-nowrap text-xs text-fg-muted">
        {done}/{total} filing{total === 1 ? "" : "s"}
      </span>
    </div>
  );
}

/** What went wrong in a run, readable: the count, the run's own error, and
 *  each filing that failed with the message the server gave for it. */
function RunFailureDetail({
  run,
  retrying,
  onRetry,
}: {
  run: ExtractionRun;
  retrying: boolean;
  onRetry: () => void;
}) {
  const failure = runFailure(run);
  // The run names its filings by id only; the results name them properly.
  // Same cache entry as the results grid, so this costs nothing when the
  // run is the one on show.
  const results = useQuery({
    queryKey: ["extraction-results", run.id, "done"],
    queryFn: () => getExtractionResults(run.id),
    enabled: failure !== null && failure.filings.length > 0,
  });
  if (!failure) return null;
  const named = new Map(
    (results.data?.rows ?? []).map((r) => [r.doc_id, [r.fiscal_year, r.doc_key].filter(Boolean).join(", ")]),
  );
  return (
    <div
      id={`run-failure-${run.id}`}
      role="region"
      aria-label={`Why run ${short(run.id)} failed`}
      className="flex max-w-4xl flex-col gap-3 text-sm"
    >
      <div>
        <p className="font-medium text-fg">{failure.headline}</p>
        {failure.message ? (
          <p className="mt-1 text-fg-muted">
            The server reported: <span className="text-fg">{failure.message}</span>
          </p>
        ) : null}
        {run.retry_of ? <p className="mt-1 text-fg-muted">This run was itself a retry of run {short(run.retry_of)}.</p> : null}
      </div>
      {failure.filings.length ? (
        <ul aria-label="Filings that failed" className="overflow-hidden rounded-md border border-line bg-surface-1">
          {failure.filings.map((f) => (
            <li key={f.docId} className="flex flex-wrap items-center gap-x-3 gap-y-1 border-b border-line px-3 py-2 last:border-b-0">
              <span className="font-medium text-fg">{named.get(f.docId) || `Filing ${short(f.docId)}`}</span>
              <StatusPill tone={runStatus(f.status).tone}>{runStatus(f.status).label}</StatusPill>
              <span className="min-w-0 basis-full text-fg-muted">
                {f.message ?? "The server gave no message for this filing."}
              </span>
            </li>
          ))}
        </ul>
      ) : null}
      <div className="flex flex-wrap items-center gap-3">
        <Button size="sm" variant="primary" busy={retrying} busyLabel="Starting" onClick={onRetry}>
          <RotateCw aria-hidden="true" className="size-3.5" />
          Retry failed reads
        </Button>
        <span className="text-xs text-fg-muted">Starts a new run that reads only the Fields this run failed to read.</span>
      </div>
    </div>
  );
}

export function RunsList({
  schemaId,
  selected,
  onSelect,
  onNewRun,
}: {
  schemaId: string;
  selected: string | null;
  onSelect: (runId: string) => void;
  /** Present => the empty state offers to start the first run. */
  onNewRun?: () => void;
}) {
  const queryClient = useQueryClient();
  const { toast } = useToast();
  const runs = useSchemaRuns(schemaId);
  const rows = runs.data?.runs ?? [];
  const [open, setOpen] = useState<ReadonlySet<string>>(() => new Set());
  const toggle = (runId: string) =>
    setOpen((was) => {
      const next = new Set(was);
      if (!next.delete(runId)) next.add(runId);
      return next;
    });

  const sendOnce = useSendOnce();
  const retry = useMutation({
    mutationFn: (runId: string) => sendOnce(runId, (key) => retryExtraction(runId, key)),
    onSuccess: (accepted, runId) => {
      void queryClient.invalidateQueries({ queryKey: runsKey(schemaId) });
      void queryClient.invalidateQueries({ queryKey: ["extraction-schema", schemaId] });
      onSelect(accepted.run_id);
      toast({
        title: "Retry started",
        description: `Run ${short(accepted.run_id)} is reading only what run ${short(runId)} failed to read.`,
        state: "running",
      });
    },
    onError: (error, runId) => {
      const nothing = (error as { status?: number }).status === 409;
      toast({
        title: nothing ? "Nothing to retry" : "The retry did not start",
        description: serverMessage(error) || `Run ${short(runId)} could not be retried. Try again.`,
        state: "failed",
      });
    },
  });
  const retrying = (runId: string) => retry.isPending && retry.variables === runId;

  const columns: DataColumn<ExtractionRun>[] = [
    {
      key: "id",
      header: "Run",
      pinned: true,
      cell: (r) => (
        <button
          type="button"
          aria-pressed={r.id === selected}
          aria-label={`Show results of run ${short(r.id)}`}
          onClick={() => onSelect(r.id)}
          className={cn(
            "transition-ui focus-ring rounded-sm font-mono text-xs hover:text-accent",
            r.id === selected ? "font-semibold text-accent" : "text-fg",
          )}
        >
          {short(r.id)}
        </button>
      ),
    },
    {
      key: "version",
      header: "Version",
      cell: (r) =>
        r.is_draft ? (
          <StatusPill title="A dry run of the draft: never FDI's values">{runVersionLabel(r)}</StatusPill>
        ) : (
          <span className="tabular">{runVersionLabel(r)}</span>
        ),
    },
    {
      key: "status",
      header: "Status",
      cell: (r) => {
        const status = runStatus(r.status);
        const isOpen = open.has(r.id);
        return (
          <span className="flex items-center gap-1.5">
            <StatusPill tone={status.tone}>{status.label}</StatusPill>
            {canRetryRun(r) ? (
              <button
                type="button"
                aria-expanded={isOpen}
                aria-controls={`run-failure-${r.id}`}
                aria-label={`Why run ${short(r.id)} failed`}
                onClick={() => toggle(r.id)}
                className="transition-ui focus-ring inline-flex h-6 items-center gap-0.5 rounded-sm px-1 text-xs text-fg-muted hover:bg-surface-3 hover:text-fg"
              >
                {isOpen ? <ChevronDown aria-hidden="true" className="size-3.5" /> : <ChevronRight aria-hidden="true" className="size-3.5" />}
                Why
              </button>
            ) : null}
          </span>
        );
      },
    },
    { key: "progress", header: "Progress", cell: (r) => <RunProgress run={r} /> },
    {
      key: "started",
      header: "Started",
      sortValue: (r) => new Date(r.created_at),
      cell: (r) => (
        <span className="block whitespace-nowrap leading-tight">
          <time dateTime={r.created_at} title={formatDateTime(r.created_at)} className="block text-fg">
            {formatRelative(r.created_at)}
          </time>
          <span className="block max-w-44 truncate text-xs text-fg-muted" title={r.started_by_email ?? undefined}>
            by {r.started_by_email ?? "you"}
          </span>
        </span>
      ),
    },
    {
      key: "duration",
      header: "Duration",
      numeric: true,
      cell: (r) => <span className="whitespace-nowrap">{formatDuration(r.duration_seconds)}</span>,
    },
    { key: "filled", header: "Filled", numeric: true, cell: (r) => r.summary.filled },
    { key: "missing", header: "Missing", numeric: true, cell: (r) => r.summary.missing },
    { key: "low", header: "Low confidence", numeric: true, cell: (r) => r.summary.low_confidence },
  ];

  return (
    <section aria-label="Runs" className="flex min-w-0 flex-col gap-2">
      <h2 className="text-base font-semibold text-fg">Runs</h2>
      <DataTable
        caption="Extraction runs of this schema"
        tableId="extraction-runs"
        columns={columns}
        rows={rows}
        rowKey={(r) => r.id}
        rowLabel={(r) => `run ${short(r.id)}`}
        loading={runs.isPending}
        error={runs.isError ? serverMessage(runs.error) || true : undefined}
        onRetry={() => void runs.refetch()}
        selectedKey={selected}
        onRowOpen={(r) => onSelect(r.id)}
        maxHeight="36rem"
        renderExpanded={(r) =>
          open.has(r.id) && canRetryRun(r) ? (
            <RunFailureDetail run={r} retrying={retrying(r.id)} onRetry={() => retry.mutate(r.id)} />
          ) : null
        }
        rowActions={(r) =>
          canRetryRun(r) ? (
            <Button size="sm" aria-label={`Retry run ${short(r.id)}`} busy={retrying(r.id)} onClick={() => retry.mutate(r.id)}>
              <RotateCw aria-hidden="true" className="size-3.5" />
              Retry
            </Button>
          ) : null
        }
        empty={
          <EmptyState
            title="No runs yet"
            description="A run reads this schema's Fields from the filings you pick."
            action={
              onNewRun ? (
                <Button variant="primary" onClick={onNewRun}>
                  Start the first run
                </Button>
              ) : undefined
            }
          />
        }
      />
    </section>
  );
}
