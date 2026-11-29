"use client";

/** The execution timeline beside a Conversation (S9, #38): planning, each
 *  specialist, tool calls and Evidence found, as they happen. Rows append
 *  without animation (the tether stays the only orchestrated motion) and
 *  are announced politely to screen readers. An Approval waiting on the
 *  Invitee is rendered as an action, with what will change. */

import { useMemo } from "react";

import type { Approval } from "@/lib/api/schema";
import type { FeedStatus } from "@/lib/sse";
import { buildTimeline, type TimelineEvent, type TimelineItem } from "@/lib/timeline";
import { FEED_STATUS_LABEL } from "@/lib/useEventFeed";

const GLYPH: Record<TimelineItem["state"], string> = {
  done: "✓",
  running: "●",
  failed: "✕",
  waiting: "◐",
};

export function Timeline({
  events,
  status,
  approvals = [],
  onDecide,
  deciding,
  label = "Execution timeline",
}: {
  events: readonly TimelineEvent[];
  status: FeedStatus;
  /** The run's Approvals (AgentRunOut.approvals), for what each will change. */
  approvals?: readonly Approval[];
  onDecide?: (runId: string, approvalId: string, decision: "approve" | "reject") => void;
  deciding?: string | null;
  label?: string;
}) {
  const items = useMemo(() => buildTimeline(events), [events]);
  const byId = useMemo(() => new Map(approvals.map((a) => [a.approval_id, a])), [approvals]);

  return (
    <section aria-label={label} className="flex flex-col" style={{ minHeight: 0 }}>
      <div
        className="flex items-center justify-between"
        style={{ padding: "var(--sp-3) var(--sp-4)", borderBottom: "1px solid var(--rule-soft)" }}
      >
        <h2 className="eyebrow">{label}</h2>
        <span className="data" style={{ fontSize: "var(--text-2xs)", color: "var(--ink-soft)" }}>
          {FEED_STATUS_LABEL[status]}
        </span>
      </div>
      {items.length === 0 ? (
        <p style={{ padding: "var(--sp-4)", fontSize: "var(--text-sm)", color: "var(--ink-soft)" }}>
          {status === "connecting" ? "Connecting…" : "Nothing has run yet. Ask a question to start."}
        </p>
      ) : null}
      <ol
        aria-live="polite"
        aria-relevant="additions text"
        style={{ overflowY: "auto", padding: "var(--sp-2) 0", minHeight: 0 }}
      >
        {items.map((item) => {
          const approval = item.approval_id ? byId.get(item.approval_id) : undefined;
          return (
            <li
              key={item.key}
              data-state={item.state}
              style={{
                display: "grid",
                gridTemplateColumns: "1.5ch 1fr",
                gap: "var(--sp-2)",
                padding: "var(--sp-2) var(--sp-4)",
                borderLeft: item.state === "waiting" ? "2px solid var(--ink)" : "2px solid transparent",
                background: item.state === "waiting" ? "var(--leaf-2)" : undefined,
              }}
            >
              <span
                aria-hidden="true"
                className="data"
                style={{
                  fontSize: "var(--text-xs)",
                  fontWeight: item.state === "done" ? 600 : 400,
                  color: item.state === "running" ? "var(--ink-soft)" : "var(--ink)",
                }}
              >
                {GLYPH[item.state]}
              </span>
              <div style={{ minWidth: 0 }}>
                <div style={{ fontSize: "var(--text-sm)" }}>
                  <span style={{ fontWeight: 600 }}>{item.actor}</span>{" "}
                  <span style={{ textDecoration: item.state === "failed" ? "line-through" : undefined }}>
                    {item.title}
                  </span>
                  <span className="sr-only"> ({item.state})</span>
                </div>
                {item.detail ? (
                  <div style={{ fontSize: "var(--text-xs)", color: "var(--ink-soft)" }}>{item.detail}</div>
                ) : null}
                {item.approval_id && onDecide ? (
                  <div style={{ marginTop: "var(--sp-2)" }}>
                    <p style={{ fontSize: "var(--text-xs)" }}>
                      <span style={{ fontWeight: 600 }}>What will change: </span>
                      {approval?.arguments_summary || approval?.action?.replace(/_/g, " ") || item.detail}
                    </p>
                    <div className="flex" style={{ gap: "var(--sp-2)", marginTop: "var(--sp-2)" }}>
                      <button
                        type="button"
                        className="btn btn-primary"
                        disabled={deciding === item.approval_id}
                        onClick={() => onDecide(item.run_id, item.approval_id!, "approve")}
                      >
                        Approve
                      </button>
                      <button
                        type="button"
                        className="btn"
                        disabled={deciding === item.approval_id}
                        onClick={() => onDecide(item.run_id, item.approval_id!, "reject")}
                      >
                        Reject
                      </button>
                    </div>
                  </div>
                ) : null}
              </div>
            </li>
          );
        })}
      </ol>
    </section>
  );
}
