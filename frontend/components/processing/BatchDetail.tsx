"use client";

/** One Batch: its state and what an admin can do about it, its money, what
 *  became of its Reports, and while it is a draft, how they get in. */

import Link from "next/link";
import { useEffect, useRef, useState } from "react";

import { Button, buttonClass } from "@/components/ui/Button";
import { EmptyState } from "@/components/ui/EmptyState";
import { ErrorState } from "@/components/ui/Feedback";
import { SkeletonText } from "@/components/ui/Skeleton";
import type { BatchDetail as Detail } from "@/lib/api/schema";
import { changeBatch, pauseBatch, resumeBatch, startBatch } from "@/lib/api/v1client";
import { ApiError } from "@/lib/auth";
import { PAGE_SIZE, countsOf, enoughLimit, reportCount, useBatch, useBatchAction } from "@/lib/batches";
import { formatDateTime, formatInr } from "@/lib/format";
import { useSendOnce } from "@/lib/sendOnce";

import { AddReports } from "./AddReports";
import { announce } from "./Announcements";
import { BatchReports } from "./BatchReports";
import { LimitDialog } from "./LimitDialog";
import { Outdated } from "./ReportProcessing";
import { Estimate, StartBatch } from "./StartBatch";
import { BatchStatus, atLimit, problemText, statusWords } from "./batchParts";
import { useBatchUploads } from "./batchUploads";

/** Key it by the Batch. */
export function BatchDetail({ batchId }: { batchId: string }) {
  const [offset, setOffset] = useState(0);
  const query = useBatch(batchId, offset);
  const batch = query.data;
  if (query.gone) {
    return (
      <EmptyState title="There is no such Batch"
        action={<Link href="/processing" className={buttonClass()}>See all Batches</Link>} />
    );
  }
  if (!batch) {
    return query.isError ? (
      <ErrorState title="The Batch did not load" error={query.error} retrying={query.isFetching}
        onRetry={() => void query.refetch()} />
    ) : (
      <div aria-busy="true" aria-label="Loading the Batch"><SkeletonText lines={5} /></div>
    );
  }
  // Its last page went away with the last Report on it.
  const last = Math.max(0, Math.ceil(reportCount(batch) / PAGE_SIZE) - 1) * PAGE_SIZE;
  if (offset > last) setOffset(last);
  return <Shown batch={batch} outdated={query.isError} offset={offset} onTurn={setOffset} turning={query.isPlaceholderData} />;
}

interface ShownProps {
  batch: Detail;
  outdated: boolean;
  offset: number;
  onTurn: (offset: number) => void;
  turning: boolean;
}

/** `problem`: it has to be read at once. */
type Notice = { text: string; problem: boolean };

function Shown({ batch, outdated, offset, onTurn, turning }: ShownProps) {
  const { act, pending } = useBatchAction(batch.id);
  const uploads = useBatchUploads(batch.id);
  const sendOnce = useSendOnce();
  const [starting, setStarting] = useState(false);
  const [limiting, setLimiting] = useState(false);
  const [notice, setNotice] = useState<Notice | null>(null);
  // What a refusal said the limit lacks. The Batch itself may not say it yet.
  const [lacking, setLacking] = useState<number | null>(null);
  const top = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const words = statusWords(batch);

  const before = useRef(words);
  useEffect(() => {
    if (before.current === words) return;
    before.current = words;
    announce(`batch-${batch.id}`, `${batch.name}: ${words}`);
  }, [batch.id, batch.name, words]);

  // A button that was busy has lost the focus; give it back with the answer.
  const wasPending = useRef(pending);
  useEffect(() => {
    const over = wasPending.current !== null && pending === null;
    wasPending.current = pending;
    // On the page or on this frame: the second half of a double click lands there.
    const lost = document.activeElement === document.body || document.activeElement === top.current;
    if (over && lost) (button.current ?? top.current)?.focus();
  }, [pending]);

  const enough = enoughLimit(batch, batch.more_needed_inr ?? lacking);

  const say = (text: string) => {
    setNotice({ text, problem: false });
    announce(`batch-${batch.id}-notice`, text);
  };
  /** True: it went through. */
  const change = async (name: string, send: () => Promise<Detail>, maybe: string): Promise<Detail | null> => {
    setNotice(null);
    try {
      return await act(name, send);
    } catch (error) {
      const refused = error instanceof ApiError
        ? (error.problem as { reason?: string; more_needed_inr?: number } | undefined) : undefined;
      if (refused?.reason === "spending_limit") setLacking(refused.more_needed_inr ?? null);
      setNotice({ text: problemText(error, maybe), problem: true });
      return null;
    }
  };

  const start = async () => {
    // It can happen only once, so nothing else tells one press from another.
    const started = await change("start", () => sendOnce(["start", batch.id], (key) => startBatch(batch.id, key)), "it may have started");
    if (started) setStarting(false);
  };
  const pause = () => change("pause", () => pauseBatch(batch.id), "it may have been paused");
  const resume = async () => {
    const now = await change("resume", () => resumeBatch(batch.id), "it may have been resumed");
    if (now?.status === "paused") {
      say("Your Resume ended the pause, but the Batch now waits at its spending limit. Only what costs nothing goes on.");
    } else if (now) setLacking(null);
  };
  const saveLimit = async (limit: number) => {
    setNotice(null);
    const now = await act("limit", () => changeBatch(batch.id, { spending_limit_inr: limit }));
    setLacking(null);
    if (now) announce(`batch-${batch.id}-notice`, `The limit is now ${formatInr(now.spending_limit_inr)}.`);
  };

  const reports = reportCount(batch);
  const whyNot =
    uploads.left > 0 ? `${uploads.left} PDF${uploads.left === 1 ? " is" : "s are"} still being uploaded.`
      : batch.outcomes.unfinished === 0 ? "Add a Report before you start it."
        : batch.spending_limit_inr > 0 ? null : "Set a spending limit before you start it.";
  // One element for all three, so the keyboard keeps its place. The rest of a
  // double click must not press what the button has become.
  const main = {
    draft: { label: "Start", busyLabel: undefined, press: () => setStarting(true), disabled: whyNot !== null },
    running: { label: "Pause", busyLabel: "Pausing", press: () => void pause(), disabled: false },
    paused: { label: "Resume", busyLabel: "Resuming", press: () => void resume(), disabled: false },
    finished: null,
  }[batch.status];
  const raise = batch.status === "paused" && enough !== null;

  return (
    <div ref={top} tabIndex={-1} role="group" aria-label={`Batch ${batch.name}`} className="focus-ring flex flex-col gap-6 rounded-sm">
      <header className="flex flex-wrap items-start justify-between gap-4">
        <div className="flex min-w-0 flex-col items-start gap-1.5">
          <h1 className="wrap-anywhere text-xl font-semibold tracking-tight text-fg">{batch.name}</h1>
          <BatchStatus batch={batch} />
          <p className="tabular text-sm text-fg">
            {`Spent ${formatInr(batch.spent_inr)} of ${formatInr(batch.spending_limit_inr)} limit`}
          </p>
          <p className="text-xs text-fg-muted">
            {[
              `Created ${formatDateTime(batch.created_at)}`,
              batch.started_at ? `started ${formatDateTime(batch.started_at)}` : "",
              batch.finished_at ? `finished ${formatDateTime(batch.finished_at)}` : "",
            ].filter(Boolean).join(", ")}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {main ? (
            <Button ref={button} variant={raise ? "secondary" : "primary"} disabled={main.disabled}
              aria-describedby={whyNot && batch.status === "draft" ? "why-not-start" : undefined}
              busy={pending === "pause" || pending === "resume"} busyLabel={main.busyLabel}
              onClick={(event) => { if (event.detail <= 1) main.press(); }}>
              {main.label}
            </Button>
          ) : null}
          <Button variant={raise ? "primary" : "secondary"} onClick={() => setLimiting(true)}>
            {raise ? "Raise the limit" : "Change limit"}
          </Button>
          {atLimit(batch) ? (
            <Button variant="ghost" disabled={pending !== null} onClick={() => void pause()}>Pause the free steps too</Button>
          ) : null}
        </div>
      </header>

      {outdated ? <Outdated /> : null}
      {notice && !(starting && notice.problem) ? (
        <p role={notice.problem ? "alert" : undefined}
          className="max-w-prose rounded-md border border-line bg-surface-2 p-3 text-sm text-fg">{notice.text}</p>
      ) : null}
      {batch.status === "draft" && whyNot ? <p id="why-not-start" className="text-sm text-fg-muted">{whyNot}</p> : null}
      {batch.status === "running" ? (
        <p className="text-sm text-fg-muted">Pause lets no further step start. What is running is finished first, and paid for.</p>
      ) : null}
      {batch.status === "paused" ? <Paused batch={batch} enough={enough} /> : null}

      <ul aria-label="What became of the Reports" className="tabular flex flex-wrap gap-x-5 gap-y-1 text-sm text-fg-muted">
        {countsOf(batch, batch.reports).map(([label, n]) => (
          <li key={label}>{label} <span className="font-medium text-fg">{n}</span></li>
        ))}
      </ul>
      {batch.status !== "finished" && reports > 0 ? <Estimate batch={batch} /> : null}

      {batch.status === "draft" ? <AddReports batchId={batch.id} uploads={uploads} /> : null}
      <BatchReports batch={batch} offset={offset} onTurn={onTurn} turning={turning}
        raiseLimit={(more) => { setLacking(more ?? null); setLimiting(true); }} />

      {starting && batch.status === "draft" ? (
        <StartBatch batch={batch} pending={pending === "start"} problem={notice?.problem ? notice.text : null}
          onStart={() => void start()} onClose={() => { setStarting(false); setNotice(null); }} />
      ) : null}
      {limiting ? <LimitDialog batch={batch} enough={enough} onSave={saveLimit} onClose={() => setLimiting(false)} /> : null}
    </div>
  );
}

function Paused({ batch, enough }: { batch: Detail; enough: number | null }) {
  const raise = enough === null ? null : `Raise the limit to at least ${formatInr(enough)}, then press Resume.`;
  return (
    <p className="max-w-prose text-sm text-fg">
      {atLimit(batch)
        ? `${raise ?? "There is room under the limit again. Press Resume to go on."} Steps that cost nothing go on meanwhile.`
        : `Paused by a person: no further step starts. Only a PDF that Azure has accepted already is still collected. ${raise ?? "Press Resume to go on."}`}
    </p>
  );
}
