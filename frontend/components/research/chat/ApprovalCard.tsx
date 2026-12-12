"use client";

/** An Approval, inline in the reply at the point the agent asked for it
 *  (UX4, #85): what it wants to do and why, what it would cost or change,
 *  and Approve / Reject with an optional note. Once decided, the card says
 *  who decided, when, how, and their note. The run then resumes in place. */

import { Minus } from "lucide-react";
import { useId, useState } from "react";

import type { ApprovalCard as Card } from "@/lib/activity";
import { formatDateTime } from "@/lib/format";
import { specialistLabel } from "@/lib/timeline";
import { Button, StatusPill, cn } from "@/components/ui";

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
  const decided = card.decidedAt ? formatDateTime(card.decidedAt) : null;
  const decidedAt = decided === "—" ? null : decided;

  return (
    <section
      data-status={card.status}
      aria-label={`Approval: ${actionLabel(card.action)}`}
      className={cn(
        "flex flex-col gap-2 rounded-md border p-3 text-sm",
        pending ? "border-warning-line bg-warning-subtle" : "border-line bg-surface-2",
      )}
    >
      <header>
        {pending ? (
          <StatusPill tone="warning">Needs your approval</StatusPill>
        ) : card.status === "approved" ? (
          <StatusPill tone="positive">{OUTCOME[card.status]}</StatusPill>
        ) : (
          <StatusPill tone="neutral" icon={Minus}>
            {OUTCOME[card.status]}
          </StatusPill>
        )}
      </header>
      <p className="text-fg">
        <span className="text-fg-muted">{who} wants to:</span> <span className="font-medium">{actionLabel(card.action)}</span>
      </p>
      {card.reason ? <p className="text-fg">{card.reason}</p> : null}
      {card.impact || card.summary ? (
        <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1 text-xs">
          {card.impact ? (
            <>
              <dt className="text-fg-muted">Impact</dt>
              <dd className="text-fg">{card.impact}</dd>
            </>
          ) : null}
          {card.summary ? (
            <>
              <dt className="text-fg-muted">Details</dt>
              <dd className="break-words font-mono text-fg-muted">{card.summary}</dd>
            </>
          ) : null}
        </dl>
      ) : null}

      {pending && onDecide ? (
        <form
          className="flex flex-col gap-2"
          onSubmit={(e) => {
            e.preventDefault();
          }}
        >
          <label htmlFor={noteId} className="text-xs font-medium text-fg-muted">
            Note <span className="font-normal">(optional)</span>
          </label>
          <textarea
            id={noteId}
            className="input"
            rows={2}
            maxLength={1000}
            value={note}
            onChange={(e) => setNote(e.target.value)}
            placeholder="Why you decided this, for the Audit log"
          />
          <div className="flex gap-2">
            <Button variant="primary" size="sm" busy={deciding} onClick={() => onDecide("approve", note)}>
              Approve
            </Button>
            <Button size="sm" disabled={deciding} onClick={() => onDecide("reject", note)}>
              Reject
            </Button>
          </div>
          {error ? (
            <p role="alert" className="text-xs text-negative">
              {error}
            </p>
          ) : null}
        </form>
      ) : null}

      {!pending ? (
        <p className="text-xs text-fg-muted">
          {card.status === "withdrawn"
            ? "The run ended before a decision, so nothing was done."
            : [`${OUTCOME[card.status]} by ${card.decidedBy ?? "you"}`, decidedAt].filter(Boolean).join(", ")}
          {card.note ? (
            <>
              <br />
              Note: <q>{card.note}</q>
            </>
          ) : null}
        </p>
      ) : null}
    </section>
  );
}
