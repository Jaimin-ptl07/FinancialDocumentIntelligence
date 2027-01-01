"use client";

/** Every Batch, newest first: its state, its money, and what became of its Reports. */

import Link from "next/link";
import { useState } from "react";

import { Button } from "@/components/ui/Button";
import { cn } from "@/components/ui/cn";
import { EmptyState } from "@/components/ui/EmptyState";
import { ErrorState } from "@/components/ui/Feedback";
import { SkeletonText } from "@/components/ui/Skeleton";
import type { Batch } from "@/lib/api/schema";
import { countsOf, reportCount, useBatches } from "@/lib/batches";
import { formatDateTime, formatInr, formatRelative } from "@/lib/format";
import { useSendOnce } from "@/lib/sendOnce";

import { NewBatch } from "./NewBatch";
import { Outdated } from "./ReportProcessing";
import { BatchStatus, Pager, TD, TH, WIDE } from "./batchParts";

const moneyWords = (b: Batch) => `${formatInr(b.spent_inr)} of ${formatInr(b.spending_limit_inr)}`;

const countWords = (b: Batch) =>
  reportCount(b) === 0
    ? "No Reports yet"
    : countsOf(b).map(([label, n], i) => `${i ? label.toLowerCase() : label} ${n}`).join(", ");

export function BatchList() {
  const [offset, setOffset] = useState(0);
  const [creating, setCreating] = useState(false);
  const sendOnce = useSendOnce();
  const batches = useBatches(offset);
  const shown = batches.data;
  return (
    <section aria-labelledby="batches-title" className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="min-w-0">
          <h2 id="batches-title" className="text-base font-semibold text-fg">Batches</h2>
          <p className="max-w-prose text-sm text-fg-muted">
            Reports processed together, under one spending limit. Everyday uploads always go first.
          </p>
        </div>
        <Button variant="primary" onClick={() => setCreating(true)}>New Batch</Button>
      </div>
      {!shown && batches.isPending ? (
        <div aria-busy="true" aria-label="Loading the Batches"><SkeletonText lines={4} /></div>
      ) : null}
      {!shown && batches.isError ? (
        <ErrorState title="The Batches did not load" error={batches.error} retrying={batches.isFetching}
          onRetry={() => void batches.refetch()} />
      ) : null}
      {shown && batches.isError ? <Outdated /> : null}
      {shown && shown.total === 0 ? (
        <EmptyState title="No Batches yet"
          description="Make one to have many Reports processed together. You start, pause and resume it, and it stops at the limit you set." />
      ) : null}
      {shown && shown.batches.length > 0 ? (
        <div className="overflow-hidden rounded-lg border border-line bg-surface-1" aria-busy={batches.isPlaceholderData}>
          <table className="w-full max-md:block">
            <caption className="sr-only">Batches</caption>
            <thead className={WIDE}>
              <tr className="border-b border-line">
                {["Batch", "Status", "Spent", "Reports", "Created"].map((h) => <th key={h} scope="col" className={TH}>{h}</th>)}
              </tr>
            </thead>
            <tbody className="max-md:block">
              {shown.batches.map((b) => (
                <tr key={b.id} className="border-b border-line last:border-b-0 hover:bg-surface-2 max-md:block">
                  <td className={cn(TD, "wrap-anywhere max-md:block max-md:pb-1")}>
                    <Link href={`/processing/${encodeURIComponent(b.id)}`}
                      className="focus-ring rounded-sm font-medium text-fg underline-offset-2 hover:underline">{b.name}</Link>
                    <span className="tabular mt-0.5 block text-xs text-fg-muted md:hidden">{moneyWords(b)} · {countWords(b)}</span>
                  </td>
                  <td className={cn(TD, "max-md:block max-md:pt-0")}><BatchStatus batch={b} /></td>
                  <td className={cn(TD, WIDE, "tabular whitespace-nowrap")}>{moneyWords(b)}</td>
                  <td className={cn(TD, WIDE, "tabular text-fg-muted")}>{countWords(b)}</td>
                  <td className={cn(TD, WIDE, "whitespace-nowrap text-fg-muted")}>
                    <span title={formatDateTime(b.created_at)}>{formatRelative(b.created_at)}</span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
      {shown ? <Pager offset={offset} total={shown.total} onTurn={setOffset} /> : null}
      {creating ? <NewBatch sendOnce={sendOnce} onClose={() => setCreating(false)} /> : null}
    </section>
  );
}
