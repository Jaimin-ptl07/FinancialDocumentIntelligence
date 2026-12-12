import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { buildActivity, type ApprovalCard as Card } from "@/lib/activity";
import type { TimelineEvent } from "@/lib/timeline";
import { ActivityBlock } from "./ActivityBlock";
import { ApprovalCard } from "./ApprovalCard";

const at = (s: number) => new Date(Date.UTC(2026, 10, 29, 10, 0, s)).toISOString();
const ev = (seq: number, type: string, payload: Record<string, unknown> = {}): TimelineEvent => ({
  id: `r1:${seq}`,
  run_id: "r1",
  seq,
  type,
  payload,
  created_at: at(seq),
});
const call = (task: string, extra: Record<string, unknown> = {}) => ({
  tool: "search_financial_tables",
  step: 1001,
  call_id: "c1",
  task_id: task,
  args: "query=revenue",
  agent: "research",
  ...extra,
});

const started: TimelineEvent[] = [
  ev(1, "run.queued"),
  ev(2, "run.started"),
  ev(3, "plan.created", {
    tasks: 2,
    specialists: ["extraction", "research"],
    task_keys: ["t1", "t2"],
    task_specialists: ["research", "extraction"],
    task_titles: ["Find revenue", "Extract capex"],
  }),
  ev(4, "task.started", { task_id: "a", specialist: "research", agent: "research", title: "Find revenue", key: "t1" }),
  ev(5, "tool.started", call("a")),
  ev(6, "tool.completed", call("a", { ok: true, duration_ms: 2300, evidence: 3, preview: "results: 3 items; total: 3" })),
  ev(7, "task.completed", { task_id: "a", status: "completed" }),
  ev(8, "task.started", { task_id: "b", specialist: "extraction", agent: "extraction", title: "Extract capex", key: "t2" }),
];

const approval = ev(9, "approval.requested", {
  approval_id: "ap1",
  action: "run_extraction",
  reason: "This extraction reads 40 values, more than the 20 FDI reads without asking.",
  impact: "40 values to read from 2 Reports, about one model call each.",
  summary: "cells=40, reports=2, threshold=20",
  tool: "run_extraction",
  agent: "extraction",
  call_id: "c2",
  task_id: "b",
});

const finished = [
  ...started,
  ev(10, "task.completed", { task_id: "b", status: "completed" }),
  ev(44, "run.completed", { status: "completed" }),
];

describe("ActivityBlock", () => {
  it("shows the plan, the steps and their tool calls while it works", async () => {
    render(<ActivityBlock activity={buildActivity("r1", started)} />);
    const block = screen.getByRole("region", { name: "What FDI did" });
    expect(within(block).getByRole("button", { expanded: true })).toHaveTextContent("Extraction agent: Extract capex");
    const plan = within(block).getByRole("region", { name: "Plan" });
    expect(within(plan).getAllByRole("listitem").map((li) => li.textContent)).toEqual([
      "Find revenue Research agent (done)",
      "Extract capex Extraction agent (running)",
    ]);
    // Each plan item carries its live state, as an icon and in words.
    expect(within(plan).getAllByRole("listitem").map((li) => li.getAttribute("data-state"))).toEqual(["done", "running"]);
    const tools = within(block).getByRole("list", { name: "Research agent's tool calls" });
    const row = within(tools).getByRole("button", { name: /Searched financial tables/ });
    expect(row).toHaveTextContent("query=revenue");
    expect(row).toHaveTextContent("3 Evidence, 2.3s");
    expect(within(tools).queryByText("results: 3 items; total: 3")).toBeNull();
    await userEvent.click(row);
    expect(within(tools).getByText("results: 3 items; total: 3")).toBeInTheDocument();
  });

  it("collapses a finished run to one line and expands it again", async () => {
    render(<ActivityBlock activity={buildActivity("r1", finished)} />);
    const toggle = screen.getByRole("button", { name: /Worked for 42s, 2 tasks, 1 tool call/ });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("region", { name: "Plan" })).toBeNull();
    await userEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("region", { name: "Plan" })).toBeInTheDocument();
  });

  it("puts the Approval inline and sends the decision with its note", async () => {
    const onDecide = vi.fn();
    render(<ActivityBlock activity={buildActivity("r1", [...started, approval])} actions={{ onDecide }} />);
    expect(screen.getByRole("button", { expanded: true })).toHaveTextContent("Waiting for your approval");
    const card = screen.getByRole("region", { name: "Approval: Run an extraction" });
    expect(card).toHaveTextContent("Extraction agent wants to: Run an extraction");
    expect(card).toHaveTextContent("more than the 20 FDI reads without asking");
    expect(card).toHaveTextContent("40 values to read from 2 Reports");
    await userEvent.type(within(card).getByLabelText(/Note/), "Needed for the board pack");
    await userEvent.click(within(card).getByRole("button", { name: "Approve" }));
    expect(onDecide).toHaveBeenCalledWith("ap1", "approve", "Needed for the board pack");
  });

  it("keeps a waiting Approval in view when the block is collapsed", async () => {
    render(<ActivityBlock activity={buildActivity("r1", [...started, approval])} actions={{ onDecide: vi.fn() }} />);
    await userEvent.click(screen.getByRole("button", { name: /Waiting for your approval/ }));
    expect(screen.getByRole("region", { name: "Approval: Run an extraction" })).toBeVisible();
  });

  it("explains a run that ended on a rejection", () => {
    const events = [
      ...started,
      approval,
      ev(10, "approval.decided", { approval_id: "ap1", decision: "rejected", action: "run_extraction", note: null, decided_by: "u1" }),
      ev(11, "run.completed", { status: "completed_partial", stop_reason: "approval_rejected" }),
    ];
    render(<ActivityBlock activity={buildActivity("r1", events)} />);
    expect(screen.getByRole("note")).toHaveTextContent(/You rejected an action it asked to take, so it stopped there/);
  });

  it("shows a failure inline with Retry and Resume", async () => {
    const onRetry = vi.fn();
    const onResume = vi.fn();
    const events = [...started, ev(9, "run.failed", { error: "TimeoutError: the model did not answer" })];
    render(<ActivityBlock activity={buildActivity("r1", events)} actions={{ onRetry, onResume }} />);
    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent("The run failed");
    expect(alert).toHaveTextContent("TimeoutError: the model did not answer");
    await userEvent.click(within(alert).getByRole("button", { name: "Retry" }));
    await userEvent.click(within(alert).getByRole("button", { name: "Resume" }));
    expect(onRetry).toHaveBeenCalledOnce();
    expect(onResume).toHaveBeenCalledOnce();
  });

  it("offers no Resume for a cancelled run", () => {
    const events = [...started, ev(9, "run.cancelled")];
    render(<ActivityBlock activity={buildActivity("r1", events)} actions={{ onRetry: vi.fn(), onResume: vi.fn() }} />);
    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent("The run was cancelled");
    expect(within(alert).queryByRole("button", { name: "Resume" })).toBeNull();
  });
});

describe("ApprovalCard", () => {
  const pending: Card = {
    kind: "approval",
    id: "e1",
    approvalId: "ap1",
    action: "overwrite_reviewed_values",
    reason: "Reading again would overwrite 1 value you accepted or corrected.",
    impact: "1 reviewed value in 1 Field across 1 Report would be replaced by a new reading.",
    summary: "fields=['CAPEXP'], values=1",
    agent: "extraction",
    tool: "run_extraction",
    status: "pending",
    note: null,
    decidedBy: null,
    decidedAt: null,
    requestedAt: at(1),
    seq: 1,
  };

  it("rejects with a note", async () => {
    const onDecide = vi.fn();
    render(<ApprovalCard card={pending} onDecide={onDecide} />);
    await userEvent.type(screen.getByLabelText(/Note/), "Keep my correction");
    await userEvent.click(screen.getByRole("button", { name: "Reject" }));
    expect(onDecide).toHaveBeenCalledWith("reject", "Keep my correction");
  });

  it("approves without a note", async () => {
    const onDecide = vi.fn();
    render(<ApprovalCard card={pending} onDecide={onDecide} />);
    await userEvent.click(screen.getByRole("button", { name: "Approve" }));
    expect(onDecide).toHaveBeenCalledWith("approve", "");
  });

  it("disables its buttons while the decision is sent and shows a refusal", () => {
    render(<ApprovalCard card={pending} onDecide={vi.fn()} deciding error="approval ap1 is already approved" />);
    expect(screen.getByRole("button", { name: "Approve" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Reject" })).toBeDisabled();
    expect(screen.getByRole("alert")).toHaveTextContent("already approved");
  });

  it("says who decided, when, how, and their note", () => {
    render(
      <ApprovalCard
        card={{ ...pending, status: "rejected", note: "Keep my correction", decidedBy: "ana@example.test", decidedAt: at(5) }}
      />,
    );
    expect(screen.queryByRole("button", { name: "Approve" })).toBeNull();
    const card = screen.getByRole("region", { name: "Approval: Overwrite values you reviewed" });
    expect(card).toHaveTextContent("Rejected by ana@example.test");
    expect(card).toHaveTextContent("Note: Keep my correction");
  });

  it("says a withdrawn Approval did nothing", () => {
    render(<ApprovalCard card={{ ...pending, status: "withdrawn" }} />);
    expect(screen.getByText(/ended before a decision, so nothing was done/)).toBeInTheDocument();
  });
});
