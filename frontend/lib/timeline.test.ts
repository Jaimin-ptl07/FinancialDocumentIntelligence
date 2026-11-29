import { describe, expect, it } from "vitest";

import { buildTimeline, pendingApprovals, type TimelineEvent } from "./timeline";

let seq = 0;
const ev = (type: string, payload: Record<string, unknown> = {}, run_id = "r1"): TimelineEvent => {
  seq++;
  return { id: `${run_id}:${seq}`, run_id, seq, type, payload, created_at: "2026-11-29T10:00:00Z" };
};

describe("buildTimeline", () => {
  it("tells an investigation as it unfolds, without model steps", () => {
    const items = buildTimeline([
      ev("run.queued", { graph: "supervisor" }),
      ev("run.started"),
      ev("scope.resolved", { company_id: "c1", fiscal_years: ["FY2024-25", "FY2025-26"], basis: "consolidated", reports: 2 }),
      ev("plan.created", { tasks: 2, specialists: ["analytics", "research"] }),
      ev("task.started", { task_id: "t1", specialist: "research" }),
      ev("agent.step", { step: 1, agent: "research" }),
      ev("tool.started", { tool: "get_financial_fact", step: 1, agent: "research" }),
      ev("tool.completed", { tool: "get_financial_fact", step: 1, agent: "research", ok: true, duration_ms: 1200, evidence: 1 }),
      ev("evidence.found", { tool: "get_financial_fact", count: 1 }),
      ev("task.completed", { task_id: "t1", status: "completed" }),
      ev("claims.verified", { verified: 3, not_verified: 1 }),
      ev("run.completed", { status: "completed", stop_reason: null, citations: 3 }),
    ]);
    expect(items.map((i) => `${i.actor}: ${i.title}`)).toEqual([
      "FDI: Queued",
      "FDI: Started",
      "Supervisor: Understood the question",
      "Supervisor: Planned 2 tasks",
      "Research agent: Finished its task",
      "Research agent: Looked up a Financial fact",
      "FDI: Found 1 piece of Evidence",
      "Verification agent: Verified 3 Claims",
      "FDI: Completed",
    ]);
    expect(items[2].detail).toBe("2 Reports · Fiscal years FY2024-25, FY2025-26 · consolidated basis");
    expect(items[3].detail).toBe("Analytics agent, Research agent");
    expect(items[5]).toMatchObject({ state: "done", detail: "1 piece of Evidence · 1.2 s" });
    expect(items[7].detail).toBe("1 not verified");
  });

  it("shows a tool still running, and a failed one struck", () => {
    const items = buildTimeline([
      ev("tool.started", { tool: "search_company_documents", step: 1, agent: "research" }),
      ev("tool.started", { tool: "inspect_evidence", step: 2, agent: "research" }),
      ev("tool.completed", { tool: "inspect_evidence", step: 2, agent: "research", ok: false }),
    ]);
    expect(items.map((i) => i.state)).toEqual(["running", "failed"]);
  });

  it("keeps an Approval actionable until it is decided", () => {
    const requested = [ev("approval.requested", { approval_id: "a1", action: "overwrite_reviewed_value" })];
    const waiting = buildTimeline(requested);
    expect(pendingApprovals(waiting).map((i) => i.approval_id)).toEqual(["a1"]);
    expect(waiting[0].detail).toBe("overwrite reviewed value");

    const decided = buildTimeline([...requested, ev("approval.decided", { approval_id: "a1", decision: "rejected" })]);
    expect(pendingApprovals(decided)).toEqual([]);
    expect(decided[0].title).toBe("Rejected by you");
  });

  it("withdraws an Approval when its run ends first, and leaves nothing running", () => {
    const items = buildTimeline([
      ev("tool.started", { tool: "run_extraction", step: 1, agent: "extraction" }),
      ev("approval.requested", { approval_id: "a2", action: "run_extraction" }),
      ev("run.cancelled"),
    ]);
    expect(pendingApprovals(items)).toEqual([]);
    expect(items.map((i) => i.state)).toEqual(["done", "done", "done"]);
    expect(items[1].title).toBe("Approval withdrawn");
  });

  it("says when a run stopped at its budget, and why", () => {
    const [item] = buildTimeline([ev("run.completed", { status: "completed_partial", stop_reason: "max_tokens" })]);
    expect(item).toMatchObject({ title: "Stopped at its budget", detail: "max tokens" });
  });

  it("ignores event types it does not know rather than drawing them raw", () => {
    expect(buildTimeline([ev("something.new", { secret: "x" })])).toEqual([]);
  });

  it("keeps runs apart in a Conversation's timeline", () => {
    const items = buildTimeline([
      ev("tool.started", { tool: "search", step: 1, agent: "research" }, "rA"),
      ev("run.completed", { status: "completed" }, "rA"),
      ev("tool.started", { tool: "search", step: 1, agent: "research" }, "rB"),
    ]);
    expect(items.map((i) => [i.run_id, i.state])).toEqual([
      ["rA", "done"],
      ["rA", "done"],
      ["rB", "running"],
    ]);
  });
});
