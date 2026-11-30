"use client";

/** What the agents did for one question, inline above its reply (UX4, #85,
 *  ADR-0021) -- the way a Claude-web reply shows its thinking and tool use.
 *
 *  - The plan is a checklist that ticks off as tasks start and finish.
 *  - Each specialist is a named step, its tool calls nested as compact rows
 *    (name, argument summary, duration) that expand to the result preview.
 *  - An Approval is a card at the point it was asked; deciding it resumes
 *    the run in place.
 *  - While running: a live elapsed timer and the current step. Once ended it
 *    collapses to one line ("Worked for 42s · 4 tasks · 11 tool calls") and
 *    expands again on demand.
 *  - A failed or cancelled run shows why, with Retry and Resume.
 *
 *  Everything is drawn from the run's events (lib/activity), so a reloaded
 *  Conversation rebuilds the same block from its persisted events. */

import { useEffect, useId, useState } from "react";

import {
  activitySummary,
  elapsedSeconds,
  formatElapsed,
  stopExplanation,
  type Entry,
  type ItemState,
  type RunActivity,
  type Step,
  type ToolRow,
} from "@/lib/activity";
import { Button, StatusMark } from "@/components/ui";
import { ApprovalCard } from "./ApprovalCard";

const GLYPH: Record<ItemState, string> = {
  pending: "○",
  running: "◌",
  done: "✓",
  failed: "✕",
  stopped: "–",
};

const STATE_WORD: Record<ItemState, string> = {
  pending: "not started",
  running: "running",
  done: "done",
  failed: "failed",
  stopped: "stopped",
};

/** The current time, ticking each second while `live`. */
export function useNow(live: boolean): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!live) return;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [live]);
  return now;
}

export interface ActivityActions {
  onDecide?: (approvalId: string, decision: "approve" | "reject", note: string) => void;
  /** The Approval whose decision is being sent. */
  deciding?: string | null;
  decideError?: string | null;
  onRetry?: () => void;
  onResume?: () => void;
  resuming?: boolean;
  resumeError?: string | null;
}

export function ActivityBlock({ activity, actions = {} }: { activity: RunActivity; actions?: ActivityActions }) {
  const ended = activity.phase === "completed" || activity.phase === "failed" || activity.phase === "cancelled";
  const waiting = activity.phase === "awaiting_approval";
  // Open while it works; collapsed once it ended -- unless the Invitee chose.
  const [chosen, setChosen] = useState<boolean | null>(null);
  const open = chosen ?? (!ended || waiting);
  const now = useNow(!ended && activity.phase !== "queued");
  const bodyId = useId();
  const explanation = stopExplanation(activity);

  return (
    <section className="activity" data-phase={activity.phase} aria-label="What FDI did">
      <button
        type="button"
        className="activity-toggle"
        aria-expanded={open}
        aria-controls={bodyId}
        onClick={() => setChosen(!open)}
      >
        <span aria-hidden="true" className="activity-caret">
          {open ? "▾" : "▸"}
        </span>
        {ended ? (
          <span className="activity-summary">{activitySummary(activity, now)}</span>
        ) : waiting ? (
          <StatusMark state="awaiting" label="Waiting for your approval" />
        ) : (
          <span className="activity-live" role="status">
            <StatusMark state="running" label={activity.phase === "queued" ? "Queued" : "Working"} />
            <span className="activity-now">{activity.current}</span>
            <span className="data chat-muted" aria-label="Elapsed">
              {formatElapsed(elapsedSeconds(activity.startedAt, null, now))}
            </span>
          </span>
        )}
      </button>

      {/* Approvals interrupt even a collapsed block: they need the Invitee. */}
      {!open
        ? activity.entries
            .filter((e) => e.kind === "approval" && e.status === "pending")
            .map((e) => <EntryView key={e.id} entry={e} actions={actions} />)
        : null}

      <div id={bodyId} hidden={!open} className="activity-body">
        {activity.plan && activity.plan.length > 0 ? (
          <section aria-label="Plan" className="activity-plan">
            <h4 className="eyebrow">Plan</h4>
            <ol>
              {activity.plan.map((item) => (
                <li key={item.key} data-state={item.state}>
                  <span aria-hidden="true" className="activity-glyph data">
                    {GLYPH[item.state]}
                  </span>
                  <span>
                    {item.title}
                    <span className="chat-muted"> · {item.agent}</span>
                    {item.attempts > 1 ? <span className="chat-muted"> · attempt {item.attempts}</span> : null}
                  </span>
                  <span className="sr-only"> ({STATE_WORD[item.state]})</span>
                </li>
              ))}
            </ol>
          </section>
        ) : null}

        {activity.entries.length > 0 ? (
          <ol className="activity-entries" aria-label="Steps" aria-live="polite" aria-relevant="additions">
            {activity.entries.map((entry) => (
              <li key={entry.id}>
                <EntryView entry={entry} actions={actions} />
              </li>
            ))}
          </ol>
        ) : null}
        {activity.resumes > 0 ? (
          <p className="chat-small chat-muted">
            Resumed from its last checkpoint {activity.resumes === 1 ? "once" : `${activity.resumes} times`}.
          </p>
        ) : null}
      </div>

      {explanation && activity.phase === "completed" ? (
        <p className="activity-note chat-small" role="note">
          {explanation}
        </p>
      ) : null}

      {activity.phase === "failed" || activity.phase === "cancelled" ? (
        <div className="activity-ended" role="alert">
          <StatusMark
            state={activity.phase === "failed" ? "failed" : "neutral"}
            label={activity.phase === "failed" ? "The run failed" : "The run was cancelled"}
          />
          {activity.error ? <p className="chat-small data">{activity.error}</p> : null}
          <div className="chat-actions">
            {actions.onRetry ? (
              <Button size="sm" onClick={actions.onRetry}>
                Retry
              </Button>
            ) : null}
            {activity.phase === "failed" && actions.onResume ? (
              <Button size="sm" variant="primary" busy={actions.resuming} onClick={actions.onResume}>
                Resume
              </Button>
            ) : null}
          </div>
          {actions.resumeError ? <p className="chat-small">{actions.resumeError}</p> : null}
        </div>
      ) : null}
    </section>
  );
}

function EntryView({ entry, actions }: { entry: Entry; actions: ActivityActions }) {
  if (entry.kind === "approval") {
    return (
      <ApprovalCard
        card={entry}
        deciding={actions.deciding === entry.approvalId}
        error={actions.deciding === null || actions.deciding === entry.approvalId ? actions.decideError : null}
        onDecide={actions.onDecide ? (decision, note) => actions.onDecide?.(entry.approvalId, decision, note) : undefined}
      />
    );
  }
  if (entry.kind === "milestone") {
    return (
      <p className="activity-milestone">
        <span aria-hidden="true" className="activity-glyph data">
          ✓
        </span>
        <span>
          {entry.text}
          {entry.detail ? <span className="chat-muted"> · {entry.detail}</span> : null}
        </span>
      </p>
    );
  }
  return <StepView step={entry} />;
}

function StepView({ step }: { step: Step }) {
  return (
    <div className="activity-step" data-state={step.state} data-superseded={step.superseded || undefined}>
      <p className="activity-step-head">
        <span aria-hidden="true" className="activity-glyph data">
          {GLYPH[step.state]}
        </span>
        <span>
          <strong>{step.agent}</strong> <span>{step.title}</span>
          {step.superseded ? <span className="chat-muted"> · retried</span> : null}
          <span className="sr-only"> ({STATE_WORD[step.state]})</span>
        </span>
      </p>
      {step.error ? <p className="activity-step-error chat-small">{step.error}</p> : null}
      {step.tools.length > 0 ? (
        <ul className="activity-tools" aria-label={`${step.agent}'s tool calls`}>
          {step.tools.map((row) => (
            <ToolRowView key={row.id} row={row} />
          ))}
        </ul>
      ) : null}
    </div>
  );
}

const TOOL_STATE: Record<ToolRow["state"], string> = {
  running: "running",
  done: "done",
  failed: "failed",
  rejected: "rejected by you",
};

function ToolRowView({ row }: { row: ToolRow }) {
  const [open, setOpen] = useState(false);
  const canOpen = Boolean(row.preview);
  const duration = row.durationMs == null ? null : `${(row.durationMs / 1000).toFixed(1)}s`;
  const label = (
    <>
      <span aria-hidden="true" className="activity-glyph data">
        {row.state === "running" ? "◌" : row.state === "done" ? "✓" : "✕"}
      </span>
      <span className="activity-tool-name">{row.label}</span>
      {row.args ? <span className="activity-tool-args data">{row.args}</span> : null}
      <span className="activity-tool-meta data">
        {[row.evidence ? `${row.evidence} Evidence` : null, duration].filter(Boolean).join(" · ")}
      </span>
      <span className="sr-only"> ({TOOL_STATE[row.state]})</span>
    </>
  );
  return (
    <li className="activity-tool" data-state={row.state}>
      {canOpen ? (
        <button type="button" className="activity-tool-row" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
          {label}
        </button>
      ) : (
        <div className="activity-tool-row">{label}</div>
      )}
      {open && row.preview ? <p className="activity-tool-preview data">{row.preview}</p> : null}
    </li>
  );
}
