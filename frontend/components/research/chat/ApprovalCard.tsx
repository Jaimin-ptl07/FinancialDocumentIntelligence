"use client";

/** An Approval, inline in the reply at the point the agent asked for it
 *  (UX4, #85): what it wants to do and why, what it would cost or change,
 *  and Approve / Reject with an optional note. Once decided, the card says
 *  who decided, when, how, and their note. The run then resumes in place. */

import { useId, useState } from "react";

import type { ApprovalCard as Card } from "@/lib/activity";
import { specialistLabel } from "@/lib/timeline";
import { Button, StatusMark } from "@/components/ui";

const ACTIONS: Record<string, string> = {
  run_extraction: "Run an extraction",
  overwrite_reviewed_values: "Overwrite values you reviewed",
};

export const actionLabel = (action: string) =>
  ACTIONS[action] ?? (action ? action.charAt(0).toUpperCase() + action.slice(1).replace(/_/g, " ") : "Take an action");

const OUTCOME: Record<Card["status"], string> = {
  pending: "Pending",
  approved: "Approved",
  rejected: "Rejected",
  withdrawn: "Withdrawn",
};

function when(iso: string | null): string | null {
  if (!iso) return null;
  const d = new Date(iso);
  return Number.isNaN(d.getTime())
    ? null
    : d.toLocaleString("en-IN", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
}

export function ApprovalCard({
  card,
  onDecide,
  deciding = false,
  error,
}: {
  card: Card;
  /** Absent when the viewer cannot decide (the run is not theirs to drive). */
  onDecide?: (decision: "approve" | "reject", note: string) => void;
  deciding?: boolean;
  error?: string | null;
}) {
  const [note, setNote] = useState("");
  const noteId = useId();
  const pending = card.status === "pending";
  const who = card.agent ? specialistLabel(card.agent) : "The agent";

  return (
    <section
      className="activity-approval"
      data-status={card.status}
      aria-label={`Approval: ${actionLabel(card.action)}`}
    >
      <header className="activity-approval-head">
        {pending ? (
          <StatusMark state="awaiting" label="Needs your approval" />
        ) : (
          <StatusMark state={card.status === "approved" ? "verified" : "neutral"} label={OUTCOME[card.status]} />
        )}
      </header>
      <p className="activity-approval-what">
        <span className="activity-approval-who">{who} wants to:</span> {actionLabel(card.action)}
      </p>
      {card.reason ? <p className="activity-approval-why">{card.reason}</p> : null}
      <dl className="activity-approval-facts">
        {card.impact ? (
          <>
            <dt>Impact</dt>
            <dd>{card.impact}</dd>
          </>
        ) : null}
        {card.summary ? (
          <>
            <dt>Details</dt>
            <dd className="data">{card.summary}</dd>
          </>
        ) : null}
      </dl>

      {pending && onDecide ? (
        <form
          className="activity-approval-form"
          onSubmit={(e) => {
            e.preventDefault();
          }}
        >
          <label htmlFor={noteId} className="eyebrow">
            Note <span className="chat-muted">(optional)</span>
          </label>
          <textarea
            id={noteId}
            className="input activity-approval-note"
            rows={2}
            maxLength={1000}
            value={note}
            onChange={(e) => setNote(e.target.value)}
            placeholder="Why you decided this, for the Audit log"
          />
          <div className="activity-approval-buttons">
            <Button variant="primary" size="sm" busy={deciding} onClick={() => onDecide("approve", note)}>
              Approve
            </Button>
            <Button size="sm" disabled={deciding} onClick={() => onDecide("reject", note)}>
              Reject
            </Button>
          </div>
          {error ? (
            <p role="alert" className="chat-small">
              {error}
            </p>
          ) : null}
        </form>
      ) : null}

      {!pending ? (
        <p className="activity-approval-outcome chat-small">
          {card.status === "withdrawn"
            ? "The run ended before a decision, so nothing was done."
            : [
                `${OUTCOME[card.status]} by ${card.decidedBy ?? "you"}`,
                when(card.decidedAt),
              ]
                .filter(Boolean)
                .join(" · ")}
          {card.note ? (
            <>
              <br />
              <span className="chat-muted">Note: </span>
              <q>{card.note}</q>
            </>
          ) : null}
        </p>
      ) : null}
    </section>
  );
}
