/** A run's events -> the activity block drawn inline above its reply (UX4,
 *  #85, ADR-0021): the plan as a checklist, each specialist as a named step
 *  with its tool calls nested under it, each Approval where it was asked,
 *  and how the run ended.
 *
 *  Pure and order-free: events are de-duplicated by id and folded in `seq`
 *  order, so the same events -- delivered out of order, twice, or replayed
 *  from the start after a reload -- always make the same block. The payload
 *  fields read here are the backend's contract (`fdi.modules.agents.routers.events`,
 *  generated into `lib/api/v1.d.ts`); a field an older run's events lack is
 *  treated as absent, never trusted. */

import type {
  ApprovalDecidedPayload,
  ApprovalRequestedPayload,
  PlanCreatedPayload,
  TaskCompletedPayload,
  TaskStartedPayload,
  ToolCompletedPayload,
  ToolStartedPayload,
} from "./api/schema";
import { specialistLabel, toolLabel, type TimelineEvent } from "./timeline";

export type RunPhase = "queued" | "running" | "awaiting_approval" | "completed" | "failed" | "cancelled";
export type ItemState = "pending" | "running" | "done" | "failed" | "stopped";

export interface PlanItem {
  key: string;
  specialist: string;
  agent: string;
  title: string;
  state: ItemState;
  /** Tasks started for this item: more than one is a retried step. */
  attempts: number;
}

export interface ToolRow {
  id: string;
  tool: string;
  label: string;
  args: string;
  state: "running" | "done" | "failed" | "rejected";
  durationMs: number | null;
  preview: string | null;
  evidence: number;
  seq: number;
}

export interface Step {
  kind: "step";
  id: string;
  taskId: string;
  key: string | null;
  specialist: string;
  agent: string;
  title: string;
  state: ItemState;
  /** A later attempt of the same plan item replaced this one. */
  superseded: boolean;
  error: string | null;
  tools: ToolRow[];
  seq: number;
}

export type ApprovalStatus = "pending" | "approved" | "rejected" | "withdrawn";

export interface ApprovalCard {
  kind: "approval";
  id: string;
  approvalId: string;
  action: string;
  reason: string | null;
  impact: string | null;
  summary: string | null;
  agent: string | null;
  tool: string | null;
  status: ApprovalStatus;
  note: string | null;
  decidedBy: string | null;
  decidedAt: string | null;
  requestedAt: string;
  seq: number;
}

/** A milestone line: the question understood, Claims verified, saved. */
export interface Milestone {
  kind: "milestone";
  id: string;
  text: string;
  detail: string | null;
  seq: number;
}

export type Entry = Step | ApprovalCard | Milestone;

export interface RunActivity {
  runId: string;
  phase: RunPhase;
  plan: PlanItem[] | null;
  /** Steps, Approval cards and milestones, where each first appeared. */
  entries: Entry[];
  startedAt: string | null;
  endedAt: string | null;
  /** What it is doing now, while running. */
  current: string | null;
  tasks: number;
  toolCalls: number;
  error: string | null;
  stopReason: string | null;
  /** Ended at its budget or on a rejected Approval, with what it had. */
  partial: boolean;
  /** Times the run was resumed from a checkpoint. */
  resumes: number;
}

const str = (v: unknown): string => (typeof v === "string" ? v : v == null ? "" : String(v));
const opt = (v: unknown): string | null => (typeof v === "string" && v ? v : null);
const num = (v: unknown): number => (typeof v === "number" ? v : Number(v) || 0);
const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

/** The run's own container task: not a step the Invitee needs to see. */
const ROOT_SPECIALISTS = new Set(["supervisor"]);

/** De-duplicated by id and ordered by seq (ties: id). */
export function orderEvents(events: readonly TimelineEvent[]): TimelineEvent[] {
  const byId = new Map<string, TimelineEvent>();
  for (const e of events) if (!byId.has(e.id)) byId.set(e.id, e);
  return [...byId.values()].sort((a, b) => a.seq - b.seq || (a.id < b.id ? -1 : a.id > b.id ? 1 : 0));
}

const toolKey = (p: Record<string, unknown>) =>
  p.call_id != null
    ? `${str(p.task_id)}:${str(p.step)}:${str(p.call_id)}`
    : // Events from before #85 carry no call id.
      `${str(p.agent)}:${str(p.step)}:${str(p.tool)}`;

export function buildActivity(runId: string, events: readonly TimelineEvent[]): RunActivity {
  const ordered = orderEvents(events.filter((e) => e.run_id === runId));
  const out: RunActivity = {
    runId,
    phase: "queued",
    plan: null,
    entries: [],
    startedAt: null,
    endedAt: null,
    current: null,
    tasks: 0,
    toolCalls: 0,
    error: null,
    stopReason: null,
    partial: false,
    resumes: 0,
  };
  const steps = new Map<string, Step>();
  const byKey = new Map<string, Step>();
  const tools = new Map<string, { row: ToolRow; step: Step }>();
  const approvals = new Map<string, ApprovalCard>();
  let loose: Step | null = null;

  const stepFor = (p: Record<string, unknown>, seq: number): Step => {
    const taskId = opt(p.task_id);
    const found = taskId ? steps.get(taskId) : undefined;
    if (found) return found;
    // A tool call outside any task the block knows (an older run, or a
    // graph without tasks): gathered under one step for its agent.
    if (!loose) {
      loose = {
        kind: "step",
        id: `loose:${runId}`,
        taskId: "",
        key: null,
        specialist: str(p.agent),
        agent: specialistLabel(p.agent),
        title: "Tool calls",
        state: "running",
        superseded: false,
        error: null,
        tools: [],
        seq,
      };
      out.entries.push(loose);
    }
    return loose;
  };

  for (const e of ordered) {
    const p = (e.payload ?? {}) as Record<string, unknown>;
    switch (e.type) {
      case "run.queued":
        out.phase = "queued";
        break;
      case "run.started":
        out.phase = "running";
        out.startedAt = out.startedAt ?? e.created_at;
        break;
      case "run.resumed":
        out.phase = "running";
        out.resumes += 1;
        out.startedAt = out.startedAt ?? e.created_at;
        // A resumed run is no longer finished: it may have failed before.
        out.endedAt = null;
        out.error = null;
        break;
      case "scope.resolved": {
        const years = Array.isArray(p.fiscal_years) ? p.fiscal_years.map(str).join(", ") : "";
        out.entries.push({
          kind: "milestone",
          id: e.id,
          text: "Understood the question",
          detail:
            [plural(num(p.reports), "Report"), years ? `Fiscal years ${years}` : null, p.basis ? `${str(p.basis)} basis` : null]
              .filter(Boolean)
              .join(" · ") || null,
          seq: e.seq,
        });
        break;
      }
      case "plan.created": {
        const plan = p as Partial<PlanCreatedPayload>;
        const keys = Array.isArray(plan.task_keys) ? plan.task_keys.map(str) : [];
        const specialists = Array.isArray(plan.task_specialists) ? plan.task_specialists.map(str) : [];
        const titles = Array.isArray(plan.task_titles) ? plan.task_titles.map(str) : [];
        // The latest plan wins (a resumed plan step re-announces the same).
        // Items are ticked from their steps once every event is folded.
        out.plan = keys.map((key, i) => ({
          key,
          specialist: specialists[i] ?? "",
          agent: specialistLabel(specialists[i]),
          title: titles[i] || `Task ${i + 1}`,
          state: "pending",
          attempts: 0,
        }));
        break;
      }
      case "task.started": {
        const t = p as Partial<TaskStartedPayload>;
        const taskId = str(t.task_id);
        const specialist = str(t.specialist ?? t.agent);
        if (!taskId || ROOT_SPECIALISTS.has(specialist)) break;
        const existing = steps.get(taskId);
        if (existing) {
          existing.state = "running";
          break;
        }
        const key = opt(t.key);
        const step: Step = {
          kind: "step",
          id: e.id,
          taskId,
          key,
          specialist,
          agent: specialistLabel(specialist),
          title: str(t.title) || specialistLabel(specialist),
          state: "running",
          superseded: false,
          error: null,
          tools: [],
          seq: e.seq,
        };
        // A retried step: the earlier attempt of the same plan item.
        const earlier = key ? byKey.get(key) : undefined;
        if (earlier && earlier.state !== "done") {
          earlier.superseded = true;
          if (earlier.state === "running") earlier.state = "stopped";
        }
        if (key) byKey.set(key, step);
        steps.set(taskId, step);
        out.entries.push(step);
        break;
      }
      case "task.completed": {
        const t = p as Partial<TaskCompletedPayload>;
        const step = steps.get(str(t.task_id));
        if (!step) break;
        const status = str(t.status) || "completed";
        step.state =
          status === "failed" ? "failed" : status === "cancelled" ? "stopped" : status === "pending" ? "pending" : "done";
        step.error = opt(t.error);
        if (status === "needs_review") step.error = "Left values for your review";
        break;
      }
      case "tool.started":
      case "tool.completed": {
        const t = p as Partial<ToolStartedPayload & ToolCompletedPayload>;
        const key = toolKey(p);
        let held = tools.get(key);
        if (!held) {
          const step = stepFor(p, e.seq);
          const row: ToolRow = {
            id: e.id,
            tool: str(t.tool),
            label: toolLabel(t.tool),
            args: str(t.args),
            state: "running",
            durationMs: null,
            preview: null,
            evidence: 0,
            seq: e.seq,
          };
          step.tools.push(row);
          held = { row, step };
          tools.set(key, held);
        }
        const { row } = held;
        if (t.args) row.args = str(t.args);
        if (e.type === "tool.completed") {
          row.state = t.rejected ? "rejected" : t.ok === false ? "failed" : "done";
          row.durationMs = t.duration_ms == null ? null : num(t.duration_ms);
          row.preview = opt(t.preview);
          row.evidence = num(t.evidence);
        } else if (row.state !== "running") {
          // A resumed step started the same call again: it is running again
          // only if it had not finished.
          break;
        }
        break;
      }
      case "approval.requested": {
        const a = p as Partial<ApprovalRequestedPayload>;
        const approvalId = str(a.approval_id);
        if (!approvalId || approvals.has(approvalId)) break;
        const card: ApprovalCard = {
          kind: "approval",
          id: e.id,
          approvalId,
          action: str(a.action),
          reason: opt(a.reason),
          impact: opt(a.impact),
          summary: opt(a.summary),
          agent: opt(a.agent),
          tool: opt(a.tool),
          status: "pending",
          note: null,
          decidedBy: null,
          decidedAt: null,
          requestedAt: e.created_at,
          seq: e.seq,
        };
        approvals.set(approvalId, card);
        out.entries.push(card);
        out.phase = "awaiting_approval";
        break;
      }
      case "approval.decided": {
        const a = p as Partial<ApprovalDecidedPayload>;
        const card = approvals.get(str(a.approval_id));
        if (!card) break;
        const decision = str(a.decision ?? (p as Record<string, unknown>).status);
        card.status = /^approve/.test(decision) ? "approved" : /^reject/.test(decision) ? "rejected" : "withdrawn";
        card.note = opt(a.note);
        card.decidedBy = opt(a.decided_by_email) ?? (a.decided_by ? "you" : null);
        card.decidedAt = e.created_at;
        if (out.phase === "awaiting_approval") out.phase = "running";
        break;
      }
      case "claims.verified":
        out.entries.push({
          kind: "milestone",
          id: e.id,
          text: `Verified ${plural(num(p.verified), "Claim")}`,
          detail: num(p.not_verified) ? `${num(p.not_verified)} not verified` : null,
          seq: e.seq,
        });
        break;
      case "extraction.planned":
        out.entries.push({
          kind: "milestone",
          id: e.id,
          text: `Extraction planned: ${plural(num(p.to_extract), "value")} to read`,
          detail:
            [num(p.reused) ? `${num(p.reused)} reused` : null, num(p.needs_review) ? `${num(p.needs_review)} need review` : null]
              .filter(Boolean)
              .join(" · ") || null,
          seq: e.seq,
        });
        break;
      case "findings.saved":
        out.entries.push({
          kind: "milestone",
          id: e.id,
          text: `Saved ${plural(num(p.findings), "Finding")} to the Research session`,
          detail: null,
          seq: e.seq,
        });
        break;
      case "report.saved":
        out.entries.push({
          kind: "milestone",
          id: e.id,
          text: "Wrote the Research report",
          detail: p.fallback ? "FDI's own body (the draft cited unverified figures)" : null,
          seq: e.seq,
        });
        break;
      case "run.completed":
        out.phase = "completed";
        out.endedAt = e.created_at;
        out.stopReason = opt(p.stop_reason);
        out.partial = str(p.status) === "completed_partial";
        break;
      case "run.failed":
        out.phase = "failed";
        out.endedAt = e.created_at;
        out.error = opt(p.error);
        break;
      case "run.cancelled":
        out.phase = "cancelled";
        out.endedAt = e.created_at;
        break;
      default:
        // agent.*, evidence.found (counted on its tool row), answer.* (the
        // reply's own), and any type a newer backend adds.
        break;
    }
  }

  const ended = out.phase === "completed" || out.phase === "failed" || out.phase === "cancelled";
  const allSteps = out.entries.filter((x): x is Step => x.kind === "step");
  // The checklist: each item ticks from its latest attempt.
  for (const item of out.plan ?? []) {
    const latest = byKey.get(item.key);
    item.attempts = allSteps.filter((s) => s.key === item.key).length;
    item.state = latest ? latest.state : "pending";
  }
  if (ended) {
    // A run that ended leaves nothing running, and withdrew what it waited on.
    for (const step of allSteps) {
      if (step.state === "running" || step.state === "pending") step.state = out.phase === "completed" ? "done" : "stopped";
      for (const row of step.tools) if (row.state === "running") row.state = out.phase === "completed" ? "done" : "failed";
    }
    for (const card of approvals.values()) if (card.status === "pending") card.status = "withdrawn";
    for (const item of out.plan ?? []) {
      if (item.state === "running") item.state = out.phase === "completed" ? "done" : "stopped";
      else if (item.state === "pending") item.state = "stopped";
    }
  } else if ([...approvals.values()].some((c) => c.status === "pending")) {
    out.phase = "awaiting_approval";
  }

  out.tasks = allSteps.filter((s) => s.taskId && !s.superseded).length;
  out.toolCalls = allSteps.reduce((n, s) => n + s.tools.length, 0);
  if (!ended) {
    const waiting = [...approvals.values()].find((c) => c.status === "pending");
    const runningStep = [...allSteps].reverse().find((s) => s.state === "running");
    const runningTool = runningStep ? [...runningStep.tools].reverse().find((r) => r.state === "running") : undefined;
    out.current = waiting
      ? "Waiting for your approval"
      : runningStep
        ? `${runningStep.agent}: ${runningTool ? runningTool.label : runningStep.title}`
        : out.phase === "queued"
          ? "Queued"
          : out.plan
            ? "Planning the next step"
            : "Understanding the question";
  }
  return out;
}

/** Every run's activity in a Conversation's feed, by run id. */
export function activityByRun(events: readonly TimelineEvent[]): Map<string, RunActivity> {
  const runIds = [...new Set(events.map((e) => e.run_id))];
  return new Map(runIds.map((id) => [id, buildActivity(id, events)]));
}

/** Seconds between two ISO times (or to `now`), never negative. */
export function elapsedSeconds(startedAt: string | null, endedAt: string | null, now: number): number {
  if (!startedAt) return 0;
  const start = Date.parse(startedAt);
  const end = endedAt ? Date.parse(endedAt) : now;
  if (!Number.isFinite(start) || !Number.isFinite(end)) return 0;
  return Math.max(0, Math.round((end - start) / 1000));
}

export function formatElapsed(seconds: number): string {
  if (seconds < 60) return `${seconds}s`;
  const m = Math.floor(seconds / 60);
  const s = seconds % 60;
  return s ? `${m}m ${s}s` : `${m}m`;
}

/** The collapsed one-line summary: "Worked for 42s · 4 tasks · 11 tool calls". */
export function activitySummary(a: RunActivity, now: number): string {
  const time = formatElapsed(elapsedSeconds(a.startedAt, a.endedAt, now));
  const verb =
    a.phase === "failed" ? "Failed after" : a.phase === "cancelled" ? "Stopped after" : a.endedAt ? "Worked for" : "Working for";
  return [`${verb} ${time}`, plural(a.tasks, "task"), plural(a.toolCalls, "tool call")].join(" · ");
}

const STOP_REASONS: Record<string, string> = {
  approval_rejected: "You rejected an action it asked to take, so it stopped there and answered from what it had verified.",
  max_steps: "It reached its step budget and answered from what it had verified.",
  max_dispatches: "It reached its task budget and answered from what it had verified.",
  max_tool_calls: "A task reached its tool-call budget.",
  max_tokens: "It reached its token budget and answered from what it had verified.",
  wall_clock: "It ran out of time and answered from what it had verified.",
  daily_spend_cap: "Your daily spend cap ran out, so it answered from what it had verified.",
};

/** Why a run stopped early, in a sentence; null when it did not. */
export function stopExplanation(a: RunActivity): string | null {
  if (!a.partial && !a.stopReason) return null;
  return (a.stopReason && STOP_REASONS[a.stopReason]) ?? "It stopped early and answered from what it had verified.";
}
