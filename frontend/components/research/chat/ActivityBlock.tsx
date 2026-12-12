"use client";

/** The plan and its progress for one question, inline above its reply (UX4,
 *  #85, ADR-0021; restyled for ADR-0028).
 *
 *  - The plan is a checklist whose items show their live state as tasks
 *    start and finish.
 *  - Each specialist is a named step, its tool calls nested as compact rows
 *    (name, argument summary, duration) that expand to the result preview.
 *  - An Approval is a card at the point it was asked; deciding it resumes
 *    the run in place.
 *  - While running the block is open, with a live elapsed timer and the
 *    current step. Once ended it collapses to one line ("Worked for 42s,
 *    4 tasks, 11 tool calls") and expands again on demand.
 *  - A failed or cancelled run shows why, with Retry and Resume.
 *
 *  Everything is drawn from the run's events (lib/activity), so a reloaded
 *  Conversation rebuilds the same block from its persisted events. */

import { Check, ChevronDown, ChevronRight, Circle, LoaderCircle, Minus, X, type LucideIcon } from "lucide-react";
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
import { Button, StatusPill, cn } from "@/components/ui";
import { ApprovalCard } from "./ApprovalCard";

const STATE_ICON: Record<ItemState, { icon: LucideIcon; className: string }> = {
  pending: { icon: Circle, className: "text-fg-subtle" },
  running: { icon: LoaderCircle, className: "text-fg-muted motion-safe:animate-spin" },
  done: { icon: Check, className: "text-positive" },
  failed: { icon: X, className: "text-negative" },
  stopped: { icon: Minus, className: "text-fg-subtle" },
};

const STATE_WORD: Record<ItemState, string> = {
  pending: "not started",
  running: "running",
  done: "done",
  failed: "failed",
  stopped: "stopped",
};

function StateIcon({ state }: { state: ItemState }) {
  const { icon: Icon, className } = STATE_ICON[state];
  return <Icon aria-hidden="true" className={cn("mt-0.5 size-3.5 shrink-0", className)} />;
}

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
  // Open while it works; collapsed once it ended -- unless the reader chose.
  const [chosen, setChosen] = useState<boolean | null>(null);
  const open = chosen ?? (!ended || waiting);
  const now = useNow(!ended && activity.phase !== "queued");
  const bodyId = useId();
  const explanation = stopExplanation(activity);
  const Caret = open ? ChevronDown : ChevronRight;

  return (
    <section
      data-phase={activity.phase}
      aria-label="What FDI did"
      className="rounded-md border border-line bg-surface-1 text-sm"
    >
      <button
        type="button"
        aria-expanded={open}
        aria-controls={bodyId}
        onClick={() => setChosen(!open)}
        className="focus-ring transition-ui flex w-full cursor-pointer items-center gap-2 rounded-md px-3 py-2 text-left hover:bg-surface-2"
      >
        <Caret aria-hidden="true" className="size-4 shrink-0 text-fg-muted" />
        {ended ? (
          <span className="tabular text-fg-muted">{activitySummary(activity, now).replaceAll(" · ", ", ")}</span>
        ) : waiting ? (
          <span role="status">
            <StatusPill tone="warning">Waiting for your approval</StatusPill>
          </span>
        ) : (
          <span role="status" className="flex min-w-0 flex-1 items-center gap-2">
            <StatusPill tone="running">{activity.phase === "queued" ? "Queued" : "Working"}</StatusPill>
            <span className="min-w-0 flex-1 truncate text-fg">{activity.current}</span>
            <span className="tabular shrink-0 text-xs text-fg-muted" aria-label="Elapsed">
              {formatElapsed(elapsedSeconds(activity.startedAt, null, now))}
            </span>
          </span>
        )}
      </button>

      {/* Approvals interrupt even a collapsed block: they need the reader. */}
      {!open ? (
        <Pending entries={activity.entries} actions={actions} />
      ) : null}

      <div id={bodyId} hidden={!open} className="border-t border-line px-3 py-3">
        <div className="flex flex-col gap-4">
          {activity.plan && activity.plan.length > 0 ? (
            <section aria-label="Plan">
              <h4 className="text-xs font-medium text-fg-muted">Plan</h4>
              <ol className="mt-2 flex flex-col gap-1.5">
                {activity.plan.map((item) => (
                  <li key={item.key} data-state={item.state} className="flex items-start gap-2">
                    <StateIcon state={item.state} />
                    <span className={cn("min-w-0", item.state === "pending" ? "text-fg-muted" : "text-fg")}>
                      {item.title} <span className="text-xs text-fg-muted">{item.agent}</span>
                      {item.attempts > 1 ? <span className="text-xs text-fg-muted">, attempt {item.attempts}</span> : null}
                      <span className="sr-only"> ({STATE_WORD[item.state]})</span>
                    </span>
                  </li>
                ))}
              </ol>
            </section>
          ) : null}

          {activity.entries.length > 0 ? (
            <ol aria-label="Steps" aria-live="polite" aria-relevant="additions" className="flex flex-col gap-3">
              {activity.entries.map((entry) => (
                <li key={entry.id}>
                  <EntryView entry={entry} actions={actions} />
                </li>
              ))}
            </ol>
          ) : null}
          {!activity.plan?.length && activity.entries.length === 0 ? (
            <p className="text-fg-muted">Nothing has been reported yet.</p>
          ) : null}
          {activity.resumes > 0 ? (
            <p className="text-xs text-fg-muted">
              Resumed from its last checkpoint {activity.resumes === 1 ? "once" : `${activity.resumes} times`}.
            </p>
          ) : null}
        </div>
      </div>

      {explanation && activity.phase === "completed" ? (
        <p role="note" className="border-t border-line px-3 py-2 text-xs text-fg-muted">
          {explanation}
        </p>
      ) : null}

      {activity.phase === "failed" || activity.phase === "cancelled" ? (
        <div
          role="alert"
          className={cn(
            "flex flex-col gap-2 rounded-b-md border-t px-3 py-3",
            activity.phase === "failed" ? "border-negative-line bg-negative-subtle" : "border-line bg-surface-2",
          )}
        >
          <div>
            {activity.phase === "failed" ? (
              <StatusPill tone="negative">The run failed</StatusPill>
            ) : (
              <StatusPill tone="neutral" icon={Minus}>
                The run was cancelled
              </StatusPill>
            )}
          </div>
          {activity.error ? <p className="break-words text-sm text-fg">{activity.error}</p> : null}
          <div className="flex flex-wrap gap-2">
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
          {actions.resumeError ? <p className="text-xs text-negative">{actions.resumeError}</p> : null}
        </div>
      ) : null}
    </section>
  );
}

function Pending({ entries, actions }: { entries: readonly Entry[]; actions: ActivityActions }) {
  const pending = entries.filter((e) => e.kind === "approval" && e.status === "pending");
  if (pending.length === 0) return null;
  return (
    <div className="flex flex-col gap-3 border-t border-line p-3">
      {pending.map((e) => (
        <EntryView key={e.id} entry={e} actions={actions} />
      ))}
    </div>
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
      <p className="flex items-start gap-2 text-fg-muted">
        <StateIcon state="done" />
        <span>
          {entry.text}
          {entry.detail ? <span className="text-xs">, {entry.detail}</span> : null}
        </span>
      </p>
    );
  }
  return <StepView step={entry} />;
}

function StepView({ step }: { step: Step }) {
  return (
    <div data-state={step.state} data-superseded={step.superseded || undefined} className={cn(step.superseded && "opacity-60")}>
      <p className="flex items-start gap-2">
        <StateIcon state={step.state} />
        <span className="min-w-0">
          <strong className="font-medium text-fg">{step.agent}</strong> <span className="text-fg">{step.title}</span>
          {step.superseded ? <span className="text-xs text-fg-muted">, retried</span> : null}
          <span className="sr-only"> ({STATE_WORD[step.state]})</span>
        </span>
      </p>
      {step.error ? <p className="mt-1 break-words pl-5 text-xs text-negative">{step.error}</p> : null}
      {step.tools.length > 0 ? (
        <ul aria-label={`${step.agent}'s tool calls`} className="mt-1 flex flex-col pl-5">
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

const TOOL_ROW = "flex w-full items-start gap-2 rounded-sm px-1 py-1 text-left text-xs";

function ToolRowView({ row }: { row: ToolRow }) {
  const [open, setOpen] = useState(false);
  const canOpen = Boolean(row.preview);
  const duration = row.durationMs == null ? null : `${(row.durationMs / 1000).toFixed(1)}s`;
  const meta = [row.evidence ? `${row.evidence} Evidence` : null, duration].filter(Boolean).join(", ");
  const label = (
    <>
      <StateIcon state={row.state === "running" ? "running" : row.state === "done" ? "done" : "failed"} />
      <span className="shrink-0 text-fg">{row.label}</span>
      {row.args ? <span className="min-w-0 flex-1 truncate font-mono text-fg-muted">{row.args}</span> : <span className="flex-1" />}
      {meta ? <span className="tabular shrink-0 text-fg-muted">{meta}</span> : null}
      <span className="sr-only"> ({TOOL_STATE[row.state]})</span>
    </>
  );
  return (
    <li data-state={row.state}>
      {canOpen ? (
        <button
          type="button"
          aria-expanded={open}
          onClick={() => setOpen((v) => !v)}
          className={cn(TOOL_ROW, "focus-ring transition-ui cursor-pointer hover:bg-surface-2")}
        >
          {label}
        </button>
      ) : (
        <div className={TOOL_ROW}>{label}</div>
      )}
      {open && row.preview ? (
        <p className="mb-1 ml-6 whitespace-pre-wrap break-words rounded-sm bg-surface-2 px-2 py-1 font-mono text-xs text-fg-muted">
          {row.preview}
        </p>
      ) : null}
    </li>
  );
}
