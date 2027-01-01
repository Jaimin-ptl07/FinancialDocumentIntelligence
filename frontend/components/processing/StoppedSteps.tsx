"use client";

/** Every step that stopped and has not succeeded since, the last one first
 *  (#226, E2 spec sec 5.2): in plain words, with the technical error beneath.
 *  An admin filters by what went wrong, and retries the chosen ones or all of
 *  one kind. */

import { useInfiniteQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useMemo, useState } from "react";

import { Button, DataTable, EmptyState, ErrorState, Select, StatusPill, type DataColumn } from "@/components/ui";
import type { StoppedStep } from "@/lib/api/schema";
import { listStoppedSteps, type RetryChoice } from "@/lib/api/v1client";
import { formatDateTime, formatRelative } from "@/lib/format";
import { useSessionGeneration } from "@/lib/llmRegistry";

import { RetryStopped } from "./RetryStopped";
import { TechnicalError } from "./TechnicalError";

/** As many Reports as the server takes at once. */
const MOST = 100;

const nameOf = (s: StoppedStep) => s.filename ?? s.doc_id;

const toggled = (set: ReadonlySet<string>, id: string): ReadonlySet<string> => {
  const next = new Set(set);
  if (!next.delete(id)) next.add(id);
  return next;
};

const NONE: ReadonlySet<string> = new Set();

export function StoppedSteps() {
  const generation = useSessionGeneration();
  const [kind, setKind] = useState<string | null>(null);
  const [chosen, setChosen] = useState(NONE);
  const [open, setOpen] = useState(NONE);
  const [retrying, setRetrying] = useState<RetryChoice | null>(null);

  const pages = useInfiniteQuery({
    queryKey: ["processing", "stopped", generation, kind],
    queryFn: ({ pageParam }) => listStoppedSteps(kind, pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
  });
  const steps = useMemo(() => {
    // A step that moved between two pages meanwhile is shown once.
    const byId = new Map((pages.data?.pages ?? []).flatMap((p) => p.steps).map((s) => [s.id, s]));
    return [...byId.values()];
  }, [pages.data]);
  const kinds = pages.data?.pages[0]?.kinds ?? [];
  const current = kinds.find((k) => k.kind === kind);
  // What has left the list is not chosen any more.
  const ids = steps.filter((s) => chosen.has(s.id)).map((s) => s.id);
  const ready = steps.filter((s) => !s.being_processed);
  const all = ready.length > 0 && ready.every((s) => chosen.has(s.id));
  const total = kinds.reduce((n, k) => n + k.steps, 0);

  const columns: DataColumn<StoppedStep>[] = [
    {
      key: "choose", header: "Choose", pinned: true, width: "w-10",
      cell: (s) => (
        <input type="checkbox" className="focus-ring" checked={chosen.has(s.id)} disabled={s.being_processed}
          aria-label={`Choose ${nameOf(s)}, ${s.title}`} onChange={() => setChosen((c) => toggled(c, s.id))} />
      ),
    },
    {
      key: "report", header: "Report", pinned: true,
      cell: (s) => (
        <div className="min-w-0 py-2">
          <Link href={`/documents/${encodeURIComponent(s.doc_id)}`}
            className="focus-ring break-words rounded-sm font-medium text-fg hover:text-accent">{nameOf(s)}</Link>
          {s.company || s.fiscal_year ? (
            <span className="block text-xs text-fg-muted">{[s.company, s.fiscal_year].filter(Boolean).join(", ")}</span>
          ) : null}
        </div>
      ),
    },
    {
      key: "step", header: "What stopped", pinned: true,
      cell: (s) => (
        <div className="flex flex-col items-start gap-1 py-2">
          <span className="text-fg">{s.title}</span>
          <span className="text-xs text-fg-muted">{s.problem}</span>
          {s.being_processed ? (
            <StatusPill tone="running" title="Other steps of this Report are at work. It can be retried when they are done.">
              Still being processed
            </StatusPill>
          ) : null}
        </div>
      ),
    },
    {
      key: "when", header: "Stopped",
      cell: (s) => <time dateTime={s.stopped_at} title={formatDateTime(s.stopped_at)} className="whitespace-nowrap">{formatRelative(s.stopped_at)}</time>,
    },
    {
      key: "error", header: "Technical error", pinned: true,
      cell: (s) => (
        <Button size="sm" variant="ghost" aria-expanded={open.has(s.id)} aria-label={`Technical error of ${nameOf(s)}, ${s.title}`}
          onClick={() => setOpen((o) => toggled(o, s.id))}>
          {open.has(s.id) ? "Hide" : "Show"}
        </Button>
      ),
    },
  ];

  const toolbar = (
    <>
      <div className="w-72">
        <Select label="What went wrong" hideLabel value={kind ?? ""}
          onChange={(e) => { setKind(e.target.value || null); setChosen(NONE); }}
          options={[
            { value: "", label: kinds.length > 0 ? `Everything (${total})` : "Everything" },
            ...kinds.map((k) => ({ value: k.kind, label: `${k.label} (${k.steps})` })),
            // Its last one was just retried: it stays chosen until another is.
            ...(kind && !current ? [{ value: kind, label: "None left of this kind" }] : []),
          ]} />
      </div>
      {ready.length > 0 ? (
        <label className="flex items-center gap-2 text-sm text-fg-muted">
          <input type="checkbox" className="focus-ring" checked={all}
            onChange={() => setChosen(all ? NONE : new Set(ready.map((s) => s.id)))} />
          Choose all shown
        </label>
      ) : null}
      <Button variant="primary" disabled={ids.length === 0 || ids.length > MOST}
        onClick={() => setRetrying({ stepIds: ids })}>
        {ids.length > 0 ? `Retry ${ids.length} chosen` : "Retry chosen"}
      </Button>
      {current ? (
        <Button onClick={() => setRetrying({ kind: current.kind })}>Retry all of this kind ({current.steps})</Button>
      ) : null}
      {ids.length > MOST ? <span role="status" className="text-sm text-fg-muted">Choose at most {MOST} at once.</span> : null}
    </>
  );

  return (
    <section aria-labelledby="stopped-title" className="flex flex-col gap-3">
      <h2 id="stopped-title" className="m-0 text-base font-semibold text-fg">Stopped steps</h2>
      {pages.isRefetchError ? (
        <ErrorState compact title="The list could not be updated; this is how it was" error={pages.error}
          retrying={pages.isFetching} onRetry={() => void pages.refetch()} />
      ) : null}
      <DataTable caption="Stopped steps" tableId="stopped-steps" columns={columns} rows={steps}
        rowKey={(s) => s.id} rowLabel={nameOf} loading={pages.isPending}
        error={pages.isLoadingError ? pages.error : undefined} onRetry={() => void pages.refetch()}
        renderExpanded={(s) => (open.has(s.id) ? <TechnicalError text={s.error} cut={s.error_cut} /> : null)}
        toolbar={toolbar}
        empty={kind ? (
          <EmptyState title="None of this kind" description="None are left that stopped in this way."
            action={<Button onClick={() => setKind(null)}>Show everything that stopped</Button>} />
        ) : (
          <EmptyState title="Nothing has stopped" description="Every step is done, at work, or waiting for its turn." />
        )} />
      {pages.isFetchNextPageError ? (
        <ErrorState compact title="The next ones did not load" error={pages.error} onRetry={() => void pages.fetchNextPage()} />
      ) : null}
      {pages.hasNextPage && !pages.isFetchNextPageError ? (
        <div>
          <Button onClick={() => void pages.fetchNextPage()} busy={pages.isFetchingNextPage} busyLabel="Loading">Load more</Button>
        </div>
      ) : null}
      {retrying ? (
        <RetryStopped choice={retrying} onClose={(asked) => { setRetrying(null); if (asked) setChosen(NONE); }} />
      ) : null}
    </section>
  );
}
