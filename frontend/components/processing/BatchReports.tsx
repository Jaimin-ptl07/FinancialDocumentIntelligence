"use client";

/** The Reports of a Batch: what happens to each, how long it took and what it
 *  cost here. Its Retry is paid for by the Batch. */

import Link from "next/link";
import { useRef, useState } from "react";

import { Button } from "@/components/ui/Button";
import { cn } from "@/components/ui/cn";
import type { BatchDetail, BatchReport, Processing } from "@/lib/api/schema";
import { getBatch, removeBatchReport, retryBatchReport } from "@/lib/api/v1client";
import { ApiError } from "@/lib/auth";
import { PAGE_SIZE, reportCount, useBatchCache } from "@/lib/batches";
import { formatInr } from "@/lib/format";

import { ReportProcessing } from "./ReportProcessing";
import type { BatchRetry } from "./RetryProcessing";
import { Pager, TD, TH, WIDE, problemText } from "./batchParts";

const ENDED = {
  complete: { state: "finished", label: "Finished" },
  with_gaps: { state: "with_gaps", label: "Finished with gaps" },
  stopped: { state: "stopped", label: "Stopped" },
} as const satisfies Record<string, { state: Processing["state"]; label: string }>;

/** How it ended here, if its status now is another one. */
function endedHere({ outcome, processing }: BatchReport): string | null {
  if (!outcome || outcome === "cancelled" || !processing || processing.state === ENDED[outcome].state) return null;
  return ENDED[outcome].label;
}

function timeWords({ minutes, doc_id }: BatchReport): string {
  if (minutes === null) return doc_id ? "Not begun" : "Not known";
  const whole = Math.round(minutes);
  if (whole < 1) return "Under 1 min";
  return whole < 60 ? `${whole} min` : `${Math.floor(whole / 60)} h ${whole % 60} min`;
}

interface Props {
  batch: BatchDetail;
  offset: number;
  onTurn: (offset: number) => void;
  /** Another page is on its way. */
  turning: boolean;
  raiseLimit: BatchRetry["raiseLimit"];
}

export function BatchReports({ batch, offset, onTurn, turning, raiseLimit }: Props) {
  const cache = useBatchCache(batch.id);
  const heading = useRef<HTMLHeadingElement>(null);
  const [removing, setRemoving] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);

  const retryOf = (docId: string): BatchRetry => ({
    send: (agreed, key) => retryBatchReport(batch.id, docId, agreed, key),
    read: async () => {
      const now = await getBatch(batch.id, PAGE_SIZE, offset);
      const processing = now.reports.find((r) => r.doc_id === docId)?.processing;
      if (!processing) throw new ApiError("The Report is no longer in the Batch.", 404);
      return processing;
    },
    raiseLimit,
  });

  const remove = async (docId: string) => {
    if (removing) return;
    setRemoving(docId);
    setProblem(null);
    try {
      await removeBatchReport(batch.id, docId);
      heading.current?.focus(); // its row goes away
    } catch (error) {
      setProblem(problemText(error, "the Report may have been removed"));
    } finally {
      setRemoving(null);
      cache.readAgain();
    }
  };

  return (
    <section aria-labelledby="batch-reports-title" className="flex flex-col gap-3">
      <div>
        <h2 id="batch-reports-title" ref={heading} tabIndex={-1} className="focus-ring rounded-sm text-base font-semibold text-fg">
          Reports
        </h2>
        {batch.status === "draft" && batch.reports.length > 0 ? (
          <p className="text-sm text-fg-muted">Removing a Report takes it out of the Batch only. FDI keeps it.</p>
        ) : null}
      </div>
      {problem ? <p role="alert" className="text-sm text-fg">{problem}</p> : null}
      {batch.reports.length === 0 ? <p className="text-sm text-fg-muted">This Batch has no Reports yet.</p> : (
        <div className="overflow-hidden rounded-lg border border-line bg-surface-1" aria-busy={turning}>
          <table className="w-full max-md:block">
            <caption className="sr-only">Reports of the Batch</caption>
            <thead className={WIDE}>
              <tr className="border-b border-line">
                <th scope="col" className={TH}>Report</th>
                <th scope="col" className={TH}>Status</th>
                <th scope="col" className={cn(TH, "text-right")}>Time</th>
                <th scope="col" className={cn(TH, "text-right")}>Cost in this Batch</th>
                {batch.status === "draft" ? <th scope="col" className={TH}><span className="sr-only">Actions</span></th> : null}
              </tr>
            </thead>
            <tbody className="max-md:block">
              {batch.reports.map((r, i) => (
                <Row key={r.doc_id ?? `deleted-${i}`} report={r}
                  batch={r.doc_id ? retryOf(r.doc_id) : undefined}
                  onStatus={(next) => void (next && r.doc_id ? cache.setProcessing(r.doc_id, next) : cache.readAgain())}
                  draft={batch.status === "draft"} removing={removing === r.doc_id}
                  onRemove={(docId) => void remove(docId)} />
              ))}
            </tbody>
          </table>
        </div>
      )}
      <Pager offset={offset} total={reportCount(batch)} onTurn={onTurn} />
    </section>
  );
}

function Row({ report: r, batch, draft, removing, onStatus, onRemove }: {
  report: BatchReport;
  batch?: BatchRetry;
  draft: boolean;
  removing: boolean;
  onStatus: (processing: Processing | null) => void;
  onRemove: (docId: string) => void;
}) {
  const name = r.filename ?? r.doc_id ?? "A Report";
  const ended = endedHere(r);
  return (
    <tr className="border-b border-line last:border-b-0 max-md:grid max-md:grid-cols-[minmax(0,1fr)_auto]">
      <td className={cn(TD, "wrap-anywhere")}>
        {r.doc_id ? (
          <Link href={`/documents/${encodeURIComponent(r.doc_id)}`}
            className="focus-ring rounded-sm font-medium text-fg underline-offset-2 hover:underline">{name}</Link>
        ) : <span className="text-fg-muted">{name}</span>}
        <p className="tabular mt-0.5 text-xs text-fg-muted md:hidden">{`Time: ${timeWords(r)} · Cost: ${formatInr(r.cost_inr)}`}</p>
      </td>
      <td className={cn(TD, "max-md:order-last max-md:col-span-2 max-md:pt-0")}>
        {r.doc_id && r.processing ? (
          <ReportProcessing compact docId={r.doc_id} name={name} processing={r.processing} batch={batch} onChange={onStatus} />
        ) : <span className="text-fg-muted">Deleted</span>}
        {ended ? <p className="mt-1 text-xs text-fg-muted">In this Batch it ended: {ended}</p> : null}
      </td>
      <td className={cn(TD, WIDE, "tabular whitespace-nowrap text-right")}>{timeWords(r)}</td>
      <td className={cn(TD, WIDE, "tabular whitespace-nowrap text-right")}>{formatInr(r.cost_inr)}</td>
      {draft ? (
        <td className={cn(TD, "text-right")}>
          {r.doc_id ? (
            <Button size="sm" variant="ghost" busy={removing} aria-label={`Remove ${name} from the Batch`}
              onClick={() => onRemove(r.doc_id!)}>Remove</Button>
          ) : null}
        </td>
      ) : null}
    </tr>
  );
}
