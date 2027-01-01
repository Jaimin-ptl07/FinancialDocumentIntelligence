"use client";

/** Asks before many Reports are retried: how many, what it will cost, and for
 *  how many that cannot be told. What is then sent is that very cost, so no
 *  more is started than was shown. Afterwards it says what came of each. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { Button, Dialog, ErrorState, SkeletonText } from "@/components/ui";
import type { RetryOutcome, StoppedRetry, StoppedRetryCost } from "@/lib/api/schema";
import { getStoppedRetryCost, retryStopped, type RetryChoice } from "@/lib/api/v1client";
import { ApiError } from "@/lib/auth";
import { formatInr } from "@/lib/format";
import { useSessionGeneration } from "@/lib/llmRegistry";

const reports = (n: number) => (n === 1 ? "1 Report" : `${n.toLocaleString("en-IN")} Reports`);

const OUTCOMES: Record<RetryOutcome, string> = {
  started: "started",
  added: "added to the Retry that is under way",
  joined: "already being retried",
  nothing_to_retry: "nothing left to retry",
  being_processed: "being processed already; try again when that is done",
  in_batch: "part of a Batch that is not finished, and left to it",
  cost_not_accepted: "would cost more than was shown; look at the cost again",
  gone: "deleted since",
  failed: "could not be retried because of an error; try again",
};

/** A refusal (too many today, or not understood) comes before any is started. */
const mayHaveStarted = (error: unknown) => !(error instanceof ApiError && error.status < 500);

/** What is not good news is listed by name. */
const FINE: readonly RetryOutcome[] = ["started", "added", "joined"];

function Cost({ cost }: { cost: StoppedRetryCost }) {
  if (cost.reports === 0) return <p className="m-0">None of them can be retried now: they are being processed, or need nothing.</p>;
  const known = cost.reports - cost.unknown_cost;
  return (
    <div className="flex flex-col gap-2">
      <p className="m-0">
        {reports(cost.reports)} will be retried. What is saved is not paid for again.
      </p>
      {known > 0 ? (
        <p className="m-0">
          {cost.cost_inr > 0 ? <>Expected cost: <strong>{formatInr(cost.cost_inr)}</strong></> : <strong>Nothing is to be paid</strong>}
          {cost.unknown_cost > 0 ? ` for ${reports(known)}` : ""}.
        </p>
      ) : null}
      {cost.unknown_cost > 0 ? (
        <p className="m-0"><strong>For {reports(cost.unknown_cost)} the cost is not known.</strong> Retrying accepts whatever it will be.</p>
      ) : null}
      {cost.from_batch > 0 ? (
        <p className="m-0">
          {reports(cost.from_batch)} came from a Batch. This Retry does not count towards its spending limit.
        </p>
      ) : null}
      {cost.not_now > 0 ? <p className="m-0 text-fg-muted">{reports(cost.not_now)} cannot be retried now and will be left out.</p> : null}
      {cost.beyond_limit > 0 ? (
        <p className="m-0 text-fg-muted">At most 100 are retried at once. {reports(cost.beyond_limit)} will be left for the next time.</p>
      ) : null}
    </div>
  );
}

function Result({ result, beyondLimit }: { result: StoppedRetry; beyondLimit: number }) {
  const count = (o: RetryOutcome) => result.reports.filter((r) => r.outcome === o).length;
  const others = result.reports.filter((r) => !FINE.includes(r.outcome));
  return (
    <div role="status" className="flex flex-col gap-2">
      <p className="m-0 font-medium">{reports(count("started"))} started.</p>
      {(["added", "joined"] as const).map((o) => (count(o) > 0 ? (
        <p key={o} className="m-0">{reports(count(o))} {OUTCOMES[o]}.</p>
      ) : null))}
      {others.length > 0 ? (
        <ul className="m-0 flex max-h-64 flex-col gap-1 overflow-auto pl-5">
          {others.map((r, i) => (
            <li key={r.doc_id ?? `gone-${i}`} className="break-words">
              {r.filename ?? "A Report"}: {OUTCOMES[r.outcome]}
            </li>
          ))}
        </ul>
      ) : null}
      {beyondLimit > 0 ? <p className="m-0">{reports(beyondLimit)} left for the next time.</p> : null}
    </div>
  );
}

export function RetryStopped({ choice, onClose }: { choice: RetryChoice; onClose: (asked: boolean) => void }) {
  const generation = useSessionGeneration();
  const client = useQueryClient();
  const cost = useQuery({
    queryKey: ["processing", "retry-cost", generation, choice],
    queryFn: () => getStoppedRetryCost(choice),
    // It is agreed to: always the cost of now, and not changed while it is read.
    gcTime: 0, staleTime: Infinity, refetchOnWindowFocus: false, refetchOnReconnect: false,
  });
  const retry = useMutation({
    mutationFn: retryStopped,
    onSettled: () => Promise.all([
      client.invalidateQueries({ queryKey: ["processing", "stopped"] }),
      client.invalidateQueries({ queryKey: ["processing", "services"] }),
    ]),
  });
  const shown = cost.data;
  const close = () => { if (!retry.isPending) onClose(retry.isSuccess || retry.isError); };
  return (
    <Dialog open onClose={close} title={retry.data ? "Retry" : "Retry these Reports?"}
      description={retry.data ? undefined : "A Report is retried as a whole: everything in it that stopped or is missing."}
      footer={retry.data ? <Button variant="primary" onClick={close}>Done</Button> : (
        <>
          <Button onClick={close} disabled={retry.isPending}>Cancel</Button>
          <Button variant="primary" busy={retry.isPending} busyLabel="Retrying"
            disabled={!shown || shown.reports === 0 || retry.isError}
            onClick={() => { if (shown) retry.mutate(shown); }}>
            {shown && shown.reports > 0 ? `Retry ${reports(shown.reports)}` : "Retry"}
          </Button>
        </>
      )}>
      <div className="text-sm text-fg">
        {cost.isPending ? <div aria-busy="true" aria-label="Working out the cost"><SkeletonText lines={2} /></div> : null}
        {cost.isError ? (
          <ErrorState compact title="The cost could not be worked out" error={cost.error}
            retrying={cost.isFetching} onRetry={() => void cost.refetch()} />
        ) : null}
        {shown && !retry.data && !retry.isError ? <Cost cost={shown} /> : null}
        {retry.isError ? (
          <ErrorState compact title={mayHaveStarted(retry.error)
            ? "Some may have been started. Close this and look at the list" : "Nothing was started"} error={retry.error} />
        ) : null}
        {retry.data ? <Result result={retry.data} beyondLimit={shown?.beyond_limit ?? 0} /> : null}
      </div>
    </Dialog>
  );
}
