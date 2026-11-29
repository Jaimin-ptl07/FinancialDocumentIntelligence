import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";

import { V1, renderWithQuery } from "@/test/render";
import { server } from "@/test/setup";
import { RunDetail } from "./RunDetail";

const run = {
  run_id: "r1", status: "awaiting_approval", graph: "supervisor", request: "Extract operating margin for ACME",
  intent: "extraction", company_id: "c1", conversation_id: null, api_job_id: null, stop_reason: null, error: null,
  cancel_requested: false, budget: {},
  usage: { steps: 4, dispatches: 2, tool_calls: 3, input_tokens: 12000, output_tokens: 800, llm_calls: 4, cost_inr: 3.456, duration_s: 41 },
  result: null,
  approvals: [{ approval_id: "a1", action: "run_extraction", arguments_summary: "cells=42, fields=Operating margin", status: "pending", decided_at: null }],
  last_event_seq: 3, dispatch_version: 2, correlation_id: "corr", created_at: "2026-11-29T10:00:00Z",
  started_at: "2026-11-29T10:00:01Z", finished_at: null,
};

describe("RunDetail", () => {
  it("shows what the run spent, its retry history and who is working now", async () => {
    server.use(
      http.get(`${V1}/agent-runs/r1`, () => HttpResponse.json(run)),
      http.get(`${V1}/agent-runs/r1/tasks`, () => HttpResponse.json({ tasks: [
        { task_id: "t1", specialist: "extraction", description: "Extract operating margin", status: "running", dependencies: [],
          tool_calls: 1, attempts: 2, result_ref: null, error: null, started_at: "2026-11-29T10:00:02Z", finished_at: null },
      ] })),
      http.get(`${V1}/agent-runs/r1/events`, () => HttpResponse.json({ run_id: "r1", events: [
        { seq: 1, type: "approval.requested", payload: { approval_id: "a1", action: "run_extraction" }, created_at: "" },
      ], next_after: 1, finished: false })),
    );
    renderWithQuery(<RunDetail runId="r1" />);
    expect(await screen.findByText("₹3.46")).toBeInTheDocument();
    expect(screen.getByText("12,800 (12,000 in)")).toBeInTheDocument();
    expect(screen.getByText("Resumed 1×")).toBeInTheDocument();
    expect(await screen.findByText("Extraction agent", { selector: "dd" })).toBeInTheDocument();
  });

  it("approves a pending Approval through the API", async () => {
    const decisions: unknown[] = [];
    server.use(
      http.get(`${V1}/agent-runs/r1`, () => HttpResponse.json(run)),
      http.get(`${V1}/agent-runs/r1/tasks`, () => HttpResponse.json({ tasks: [] })),
      http.get(`${V1}/agent-runs/r1/events`, ({ request }) =>
        request.headers.get("accept")?.includes("text/event-stream")
          ? new HttpResponse(
              `id: 1\nevent: approval.requested\ndata: ${JSON.stringify({ run_id: "r1", seq: 1, type: "approval.requested", payload: { approval_id: "a1", action: "run_extraction" }, created_at: "" })}\n\n`,
              { headers: { "content-type": "text/event-stream" } },
            )
          : HttpResponse.json({ run_id: "r1", events: [], next_after: 1, finished: false }),
      ),
      http.post(`${V1}/agent-runs/r1/approvals/a1`, async ({ request }) => {
        decisions.push(await request.json());
        return HttpResponse.json({ ...run, status: "queued", approvals: [] }, { status: 202 });
      }),
    );
    renderWithQuery(<RunDetail runId="r1" />);
    expect(await screen.findByText(/cells=42, fields=Operating margin/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Approve" }));
    await waitFor(() => expect(decisions).toEqual([{ decision: "approve" }]));
  });
});
