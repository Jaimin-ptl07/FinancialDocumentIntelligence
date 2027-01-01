"use client";

/** What happens to one Report, in the API's own words (E2 spec §9): its state,
 *  whether its Search and its Figures can be used, and its Retry. In full it
 *  also shows the steps and everything that is missing.
 *
 *  Give it `processing` where a list already has it; otherwise it asks for the
 *  status itself and follows it while it moves. */

import { AlertTriangle, Check, ChevronDown, CircleDashed, Clock, type LucideIcon } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";

import { Button } from "@/components/ui/Button";
import { cn } from "@/components/ui/cn";
import { ErrorState } from "@/components/ui/Feedback";
import { Skeleton } from "@/components/ui/Skeleton";
import { type PillTone, StatusPill } from "@/components/ui/StatusPill";
import type { Processing } from "@/lib/api/schema";
import { isMoving, useProcessing, useSetProcessing } from "@/lib/processing";
import { announce } from "./Announcements";
import { type BatchRetry, RetryProcessing } from "./RetryProcessing";

interface Props {
  docId: string;
  /** What the reader calls the Report: its file name. */
  name: string;
  /** Without the steps, for a short row. */
  compact?: boolean;
  processing?: Processing;
  /** Its Retry is this Batch's. */
  batch?: BatchRetry;
  /** A Retry brought a newer status; null: the Report is gone. */
  onChange?: (processing: Processing | null) => void;
}

export function ReportProcessing({ docId, name, compact = false, processing, batch, onChange }: Props) {
  const own = useProcessing(docId, { enabled: processing === undefined });
  const setOwn = useSetProcessing(docId);
  const shown = processing ?? own.data;

  if (!processing && own.gone) return <p className="text-xs text-fg-muted">This Report no longer exists.</p>;
  if (!shown) {
    return own.isError ? (
      <ErrorState
        compact
        title="The status did not load"
        onRetry={() => void own.refetch()}
        retrying={own.isRefetching}
      />
    ) : (
      <div aria-busy="true">
        <span className="sr-only">Loading the status</span>
        <Skeleton width="8rem" height="1.25rem" />
      </div>
    );
  }
  return (
    <Status
      docId={docId}
      name={name}
      compact={compact}
      processing={shown}
      batch={batch}
      outdated={!processing && own.isError}
      onChange={(next) => {
        if (next && !processing) void setOwn(next);
        onChange?.(next);
      }}
    />
  );
}

const PILLS: Record<Processing["state"], { label: string; tone: PillTone; icon?: LucideIcon }> = {
  waiting: { label: "Waiting", tone: "pending" },
  processing: { label: "Processing", tone: "running" },
  retrying: { label: "Retrying", tone: "pending", icon: Clock },
  waiting_for_service: { label: "Waiting for a service", tone: "pending", icon: Clock },
  finished: { label: "Finished", tone: "positive" },
  with_gaps: { label: "Finished with gaps", tone: "warning" },
  stopped: { label: "Stopped", tone: "negative" },
};

type Pill = (typeof PILLS)[Processing["state"]];

/** Null: a state this version does not know, from a newer API. */
function pillOf(p: Processing): Pill | null {
  const pill = (PILLS as Partial<typeof PILLS>)[p.state] ?? null;
  return pill && p.updating ? { ...pill, label: "Updating" } : pill;
}

/** Said of a status or a list whose last check failed. */
export function Outdated() {
  return <p className="text-xs text-fg-muted">This may be out of date: the last check got no answer.</p>;
}

function Status({
  docId,
  name,
  compact,
  processing: p,
  batch,
  outdated,
  onChange,
}: Required<Omit<Props, "batch">> & Pick<Props, "batch"> & {
  /** The last time it was asked for, no answer came. */
  outdated: boolean;
}) {
  const group = useRef<HTMLDivElement>(null);
  const pill = pillOf(p);

  // Said when the state changes, not when the message does: that has every count.
  const state = `${p.state}${p.updating ? " updating" : ""}`;
  const last = useRef(state);
  useEffect(() => {
    if (last.current === state) return;
    last.current = state;
    announce(docId, `${name}: ${p.message}`);
  }, [docId, name, state, p.message]);

  const retried = (next: Processing) => {
    onChange(next);
    // Retry goes away with its reason; keep the keyboard's place.
    const at = document.activeElement;
    if (!next.can_retry && (at === document.body || group.current?.contains(at))) group.current?.focus();
  };

  return (
    <div
      ref={group}
      role="group"
      aria-label={`Processing of ${name}`}
      tabIndex={-1}
      className="focus-ring flex min-w-0 flex-col items-start gap-1.5 rounded-sm"
    >
      {pill ? (
        <StatusPill tone={pill.tone} icon={pill.icon}>
          {pill.label}
        </StatusPill>
      ) : (
        <StatusPill className="h-auto whitespace-normal">{p.message}</StatusPill>
      )}
      {/* When finished, the two parts below say the message word for word. */}
      {!pill || p.state === "finished" ? null : <p className="tabular text-xs text-fg">{p.message}</p>}
      <Parts processing={p} />
      {outdated ? <Outdated /> : null}
      {p.can_retry ? (
        <RetryProcessing
          docId={docId}
          name={name}
          processing={p}
          batch={batch}
          onStatus={retried}
          onGone={() => onChange(null)}
          onLeave={() => group.current?.focus()}
        />
      ) : null}
      {compact ? null : <Steps name={name} processing={p} />}
    </div>
  );
}

const NOT_YET = { icon: CircleDashed, className: "text-fg-muted" };
const READY = { icon: Check, className: "text-positive" };
const ATTENTION = { icon: AlertTriangle, className: "text-warning" };

type Part = { text: string; icon: LucideIcon; className: string };

// Partial: a newer API may say something else, which is then left out.
const SEARCH: Partial<Record<Processing["search"], Part>> = {
  ready: { text: "Search ready", ...READY },
  not_ready: { text: "Search not ready", ...NOT_YET },
};
const FIGURES: Partial<Record<Processing["figures"], Part>> = {
  ready: { text: "Figures ready", ...READY },
  incomplete: { text: "Figures incomplete", ...ATTENTION },
  needs_confirmation: { text: "Figures need confirmation", ...ATTENTION },
  not_ready: { text: "Figures not ready", ...NOT_YET },
};

/** What can be used now, also during an update. */
function Parts({ processing: p }: { processing: Processing }) {
  return (
    <ul className="flex flex-wrap gap-x-3 gap-y-1 text-xs text-fg-muted">
      {[SEARCH[p.search], FIGURES[p.figures]].filter((part) => part !== undefined).map(({ text, icon: Icon, className }) => (
        <li key={text} className="flex items-center gap-1 whitespace-nowrap">
          <Icon aria-hidden="true" className={cn("size-3", className)} />
          {text}
        </li>
      ))}
    </ul>
  );
}

const STEP_WORDS: Record<Processing["steps"][number]["status"], string> = {
  done: "Done",
  running: "Running",
  queued: "Queued",
  failed: "Stopped",
  not_done: "Not done",
};

function Steps({ name, processing: p }: { name: string; processing: Processing }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  if (p.steps_total === 0) return null;
  return (
    <div className="flex w-full flex-col items-start gap-1.5">
      {isMoving(p) ? (
        <div
          role="progressbar"
          aria-label={`Steps done for ${name}`}
          aria-valuemin={0}
          aria-valuemax={p.steps_total}
          aria-valuenow={p.steps_done}
          aria-valuetext={`${p.steps_done} of ${p.steps_total} steps`}
          className="h-1.5 w-40 max-w-full overflow-hidden rounded-full bg-surface-2"
        >
          <div
            className="h-full rounded-full bg-fg-muted"
            style={{ width: `${(p.steps_done / p.steps_total) * 100}%` }}
          />
        </div>
      ) : null}
      <Button
        size="sm"
        variant="ghost"
        className="-ml-2"
        aria-expanded={open}
        aria-controls={open ? id : undefined}
        aria-label={`Steps of ${name}: ${p.steps_done} of ${p.steps_total} done`}
        onClick={() => setOpen((now) => !now)}
      >
        <span className="tabular">
          Steps: {p.steps_done} of {p.steps_total} done
        </span>
        <ChevronDown aria-hidden="true" className={cn("size-3", open && "rotate-180")} />
      </Button>
      {open ? (
        <div id={id} className="flex w-full flex-col gap-2 text-xs">
          {p.gaps.length > 0 ? (
            <div>
              <p className="font-medium text-fg">What is missing</p>
              <ul className="list-disc pl-4 text-fg-muted">
                {p.gaps.map((gap) => (
                  <li key={gap}>{gap}</li>
                ))}
              </ul>
            </div>
          ) : null}
          <ol className="flex flex-col gap-1">
            {p.steps.map((step) => (
              <li key={step.name}>
                <span className="flex justify-between gap-3">
                  <span className="text-fg">{step.title}</span>
                  <span className={cn("shrink-0", step.status === "failed" ? "text-negative" : "text-fg-muted")}>
                    {STEP_WORDS[step.status]}
                  </span>
                </span>
                {step.problem ? <span className="text-fg-muted">{step.problem}</span> : null}
              </li>
            ))}
          </ol>
        </div>
      ) : null}
    </div>
  );
}
