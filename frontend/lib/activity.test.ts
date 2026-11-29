import { describe, expect, it } from "vitest";

import {
  activityByRun,
  activitySummary,
  buildActivity,
  elapsedSeconds,
  formatElapsed,
  orderEvents,
  stopExplanation,
  type ApprovalCard,
  type Step,
} from "./activity";
import type { TimelineEvent } from "./timeline";

const at = (s: number) => new Date(Date.UTC(2026, 10, 29, 10, 0, s)).toISOString();

const ev = (seq: number, type: string, payload: Record<string, unknown> = {}, run_id = "r1"): TimelineEvent => ({
  id: `${run_id}:${seq}`,
  run_id,
  seq,
  type,
  payload,
  created_at: at(seq),
});

const tool = (task: string, call: string, extra: Record<string, unknown> = {}) => ({
  tool: "get_financial_fact",
  step: 1001,
  call_id: call,
  task_id: task,
  args: "concept=RFOGRS, fiscal_year=FY2025-26",
  agent: "research",
  ...extra,
});

/** An investigation: plan of two tasks, one tool call each, an answer. */
const investigation: TimelineEvent[] = [
  ev(1, "run.queued", { graph: "supervisor" }),
  ev(2, "run.started"),
  ev(3, "task.started", { task_id: "root", specialist: "supervisor", agent: "supervisor", title: "Plan, delegate" }),
  ev(4, "scope.resolved", { reports: 2, fiscal_years: ["FY2025-26"], basis: "consolidated" }),
  ev(5, "plan.created", {
    tasks: 2,
    specialists: ["analytics", "research"],
    task_keys: ["t1", "t2"],
    task_specialists: ["research", "analytics"],
    task_titles: ["Find revenue", "Compute the margin"],
  }),
  ev(6, "task.started", { task_id: "a", specialist: "research", agent: "research", title: "Find revenue", key: "t1" }),
  ev(7, "tool.started", tool("a", "c1")),
  ev(8, "tool.completed", tool("a", "c1", { ok: true, duration_ms: 1200, evidence: 1, preview: "value: 267021" })),
  ev(9, "task.completed", { task_id: "a", status: "completed", agent: "research", title: "Find revenue" }),
  ev(10, "task.started", { task_id: "b", specialist: "analytics", agent: "analytics", title: "Compute the margin", key: "t2" }),
  ev(11, "tool.started", tool("b", "c1", { tool: "calculate_metric", agent: "analytics", args: "metric=OPM" })),
  ev(12, "answer.delta", { answer_id: "x", index: 0, count: 1, kind: "answer", text: "Revenue was" }),
  ev(13, "tool.completed", tool("b", "c1", { tool: "calculate_metric", agent: "analytics", args: "metric=OPM", ok: true, duration_ms: 300, evidence: 0, preview: "value: 0.18" })),
  ev(14, "task.completed", { task_id: "b", status: "completed" }),
  ev(15, "claims.verified", { verified: 2, not_verified: 0 }),
  ev(16, "answer.completed", { message_id: "m2", kind: "answer" }),
  ev(17, "task.completed", { task_id: "root", status: "completed" }),
  ev(18, "run.completed", { status: "completed", stop_reason: null, citations: 1 }),
];

const steps = (events: TimelineEvent[]) =>
  buildActivity("r1", events).entries.filter((e): e is Step => e.kind === "step");

describe("buildActivity", () => {
  it("draws the plan, each specialist with its tool calls, and the milestones", () => {
    const a = buildActivity("r1", investigation);
    expect(a.phase).toBe("completed");
    expect(a.plan?.map((i) => [i.key, i.title, i.agent, i.state])).toEqual([
      ["t1", "Find revenue", "Research agent", "done"],
      ["t2", "Compute the margin", "Analytics agent", "done"],
    ]);
    // The run's own container task is not a step.
    expect(steps(investigation).map((s) => [s.agent, s.title, s.state])).toEqual([
      ["Research agent", "Find revenue", "done"],
      ["Analytics agent", "Compute the margin", "done"],
    ]);
    const [research, analytics] = steps(investigation);
    expect(research.tools).toHaveLength(1);
    expect(research.tools[0]).toMatchObject({
      label: "Looked up a Financial fact",
      args: "concept=RFOGRS, fiscal_year=FY2025-26",
      state: "done",
      durationMs: 1200,
      evidence: 1,
      preview: "value: 267021",
    });
    // The same call id under another task is another call.
    expect(analytics.tools.map((t) => t.label)).toEqual(["Calculated a Metric"]);
    expect(a.entries.filter((e) => e.kind === "milestone").map((e) => (e as { text: string }).text)).toEqual([
      "Understood the question",
      "Verified 2 Claims",
    ]);
    expect(a.tasks).toBe(2);
    expect(a.toolCalls).toBe(2);
    expect(a.startedAt).toBe(at(2));
    expect(a.endedAt).toBe(at(18));
  });

  it("ticks the checklist as tasks start and finish, and says what it is doing now", () => {
    const partway = buildActivity("r1", investigation.slice(0, 11));
    expect(partway.phase).toBe("running");
    expect(partway.plan?.map((i) => i.state)).toEqual(["done", "running"]);
    expect(partway.current).toBe("Analytics agent: Calculated a Metric");
    const planned = buildActivity("r1", investigation.slice(0, 5));
    expect(planned.plan?.map((i) => i.state)).toEqual(["pending", "pending"]);
    expect(planned.current).toBe("Planning the next step");
    expect(buildActivity("r1", investigation.slice(0, 1)).current).toBe("Queued");
  });

  it("is the same whatever the delivery order, and ignores duplicates", () => {
    const shuffled = [...investigation].reverse();
    const doubled = [...investigation, ...investigation.slice(4, 12)];
    const expected = buildActivity("r1", investigation);
    expect(buildActivity("r1", shuffled)).toEqual(expected);
    expect(buildActivity("r1", doubled)).toEqual(expected);
    expect(orderEvents(doubled).map((e) => e.seq)).toEqual(investigation.map((e) => e.seq));
  });

  it("keeps each run's activity apart when a Conversation interleaves runs and answer pieces", () => {
    const second = investigation.map((e) => ev(e.seq, e.type, e.payload, "r2"));
    const mixed = investigation.flatMap((e, i) => [e, second[i]]);
    const byRun = activityByRun(mixed);
    expect([...byRun.keys()]).toEqual(["r1", "r2"]);
    expect(byRun.get("r2")?.toolCalls).toBe(2);
    expect(byRun.get("r1")).toEqual(buildActivity("r1", investigation));
  });

  it("shows a retried step as a new attempt of the same plan item", () => {
    const events = [
      ...investigation.slice(0, 7),
      // The worker died mid-call; the resumed run starts task t1 again.
      ev(8, "run.resumed", { dispatch_version: 2 }),
      ev(9, "task.started", { task_id: "a2", specialist: "research", agent: "research", title: "Find revenue", key: "t1" }),
      ev(10, "tool.started", tool("a2", "c9")),
    ];
    const a = buildActivity("r1", events);
    const [first, retry] = a.entries.filter((e): e is Step => e.kind === "step");
    expect(first.superseded).toBe(true);
    expect(first.state).toBe("stopped");
    expect(retry.state).toBe("running");
    expect(a.plan?.[0]).toMatchObject({ state: "running", attempts: 2 });
    expect(a.resumes).toBe(1);
    expect(a.tasks).toBe(1);
  });

  it("merges a tool call started again on resume into one row", () => {
    const events = [
      ...investigation.slice(0, 7),
      ev(20, "run.resumed", { dispatch_version: 2 }),
      ev(21, "tool.started", tool("a", "c1")),
      ev(22, "tool.completed", tool("a", "c1", { ok: true, duration_ms: 50, evidence: 0, preview: "value: 1" })),
    ];
    const [research] = steps(events);
    expect(research.tools).toHaveLength(1);
    expect(research.tools[0].state).toBe("done");
  });

  it("rebuilds a finished run from its persisted events, deltas filtered out", () => {
    const persisted = investigation.filter((e) => e.type !== "answer.delta");
    const a = buildActivity("r1", persisted);
    expect(a.phase).toBe("completed");
    expect(a.toolCalls).toBe(2);
    expect(activitySummary(a, Date.now())).toBe("Worked for 16s · 2 tasks · 2 tool calls");
  });

  it("puts an Approval where it was asked and records the decision and note", () => {
    const asked = [
      ...investigation.slice(0, 7),
      ev(8, "approval.requested", {
        approval_id: "ap1",
        action: "run_extraction",
        reason: "This extraction reads 40 values, more than the 20 FDI reads without asking.",
        impact: "40 values to read from 2 Reports, about one model call each.",
        summary: "cells=40, reports=2, threshold=20",
        tool: "run_extraction",
        agent: "extraction",
        call_id: "c2",
        task_id: "a",
      }),
    ];
    const waiting = buildActivity("r1", asked);
    expect(waiting.phase).toBe("awaiting_approval");
    expect(waiting.current).toBe("Waiting for your approval");
    const card = waiting.entries.at(-1) as ApprovalCard;
    expect(card).toMatchObject({ kind: "approval", status: "pending", action: "run_extraction", impact: expect.stringContaining("40 values") });

    const decided = buildActivity("r1", [
      ...asked,
      ev(9, "approval.decided", {
        approval_id: "ap1",
        decision: "rejected",
        note: "Too costly today",
        action: "run_extraction",
        decided_by: "u1",
        decided_by_email: "ana@example.test",
      }),
      ev(10, "tool.completed", tool("a", "c2", { tool: "run_extraction", ok: false, rejected: true, duration_ms: 0, evidence: 0, preview: "not run: you rejected it" })),
      ev(11, "run.completed", { status: "completed_partial", stop_reason: "approval_rejected" }),
    ]);
    const after = decided.entries.find((e): e is ApprovalCard => e.kind === "approval")!;
    expect(after).toMatchObject({ status: "rejected", note: "Too costly today", decidedBy: "ana@example.test", decidedAt: at(9) });
    expect(decided.partial).toBe(true);
    expect(stopExplanation(decided)).toMatch(/You rejected an action/);
    const [research] = decided.entries.filter((e): e is Step => e.kind === "step");
    const rejected = research.tools.find((t) => t.tool === "run_extraction");
    expect(rejected?.state).toBe("rejected");
  });

  it("withdraws an Approval the run ended without, and leaves nothing running", () => {
    const a = buildActivity("r1", [
      ...investigation.slice(0, 7),
      ev(8, "approval.requested", { approval_id: "ap1", action: "delete_report", summary: "target=7" }),
      ev(9, "run.cancelled"),
    ]);
    expect(a.phase).toBe("cancelled");
    expect((a.entries.find((e) => e.kind === "approval") as ApprovalCard).status).toBe("withdrawn");
    const [research] = a.entries.filter((e): e is Step => e.kind === "step");
    expect(research.state).toBe("stopped");
    expect(research.tools[0].state).toBe("failed");
  });

  it("carries a failure's error and is live again once resumed", () => {
    const failed = [...investigation.slice(0, 7), ev(8, "run.failed", { error: "TimeoutError: the model did not answer" })];
    const a = buildActivity("r1", failed);
    expect(a.phase).toBe("failed");
    expect(a.error).toBe("TimeoutError: the model did not answer");
    expect(activitySummary(a, Date.now())).toMatch(/^Failed after 6s/);
    const resumed = buildActivity("r1", [...failed, ev(9, "run.resumed", { dispatch_version: 2 })]);
    expect(resumed.phase).toBe("running");
    expect(resumed.error).toBeNull();
    expect(resumed.endedAt).toBeNull();
  });

  it("gathers tool calls from events older than #85 under one step", () => {
    const a = buildActivity("r1", [
      ev(1, "run.started"),
      ev(2, "tool.started", { tool: "search", step: 1 }),
      ev(3, "tool.completed", { tool: "search", step: 1, ok: true, duration_ms: 10, evidence: 2 }),
    ]);
    const [step] = a.entries.filter((e): e is Step => e.kind === "step");
    expect(step.title).toBe("Tool calls");
    expect(step.tools).toHaveLength(1);
    expect(step.tools[0]).toMatchObject({ state: "done", evidence: 2, args: "" });
  });
});

describe("the collapsed summary", () => {
  it("reads as time, tasks and tool calls", () => {
    const a = buildActivity("r1", investigation);
    expect(activitySummary(a, 0)).toBe("Worked for 16s · 2 tasks · 2 tool calls");
  });

  it("counts the elapsed time live while running", () => {
    const running = buildActivity("r1", investigation.slice(0, 8));
    const now = Date.parse(at(2)) + 42_000;
    expect(elapsedSeconds(running.startedAt, running.endedAt, now)).toBe(42);
    expect(activitySummary(running, now)).toBe("Working for 42s · 1 task · 1 tool call");
  });

  it("formats minutes", () => {
    expect(formatElapsed(42)).toBe("42s");
    expect(formatElapsed(120)).toBe("2m");
    expect(formatElapsed(125)).toBe("2m 5s");
    expect(elapsedSeconds(null, null, 0)).toBe(0);
  });
});
