"use client";

/** The minimal activity line under a question while its run works (UX3,
 *  #84): what it is doing now, and -- when a decision is needed -- a way to
 *  the Approval. It sits in the reply's `activity` slot, which #85 fills
 *  with the full activity block (plan checklist, specialists, tool rows and
 *  inline Approval cards). */

import { useMemo } from "react";

import { buildTimeline, pendingApprovals, type TimelineEvent } from "@/lib/timeline";
import { StatusMark } from "@/components/ui";

export function RunStatusLine({
  events,
  runStatus,
  onReview,
}: {
  /** This run's events only. */
  events: readonly TimelineEvent[];
  runStatus: string | null;
  /** Open the activity panel, where the Approval is decided. */
  onReview?: () => void;
}) {
  const items = useMemo(() => buildTimeline(events), [events]);
  const waiting = pendingApprovals(items).length > 0 || runStatus === "awaiting_approval";
  const tools = items.filter((i) => i.kind === "tool").length;
  const current = [...items].reverse().find((i) => i.state === "running") ?? items[items.length - 1];
  const doing = runStatus === "queued" && items.length <= 1 ? "Queued" : (current?.title ?? "Starting");

  return (
    <div className="chat-activity" role="status">
      {waiting ? (
        <>
          <StatusMark state="awaiting" label="Waiting for your approval" />
          {onReview ? (
            <button type="button" className="btn btn-sm" onClick={onReview}>
              Review
            </button>
          ) : null}
        </>
      ) : (
        <>
          <StatusMark state="running" label="Working" />
          <span className="chat-activity-now">{doing}</span>
          {tools ? <span className="chat-muted data">{tools} tool calls</span> : null}
          {onReview ? (
            <button type="button" className="btn btn-sm btn-ghost" onClick={onReview}>
              Activity
            </button>
          ) : null}
        </>
      )}
    </div>
  );
}
