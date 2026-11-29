import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { describe, expect, it, vi } from "vitest";

import { useRunEvents } from "@/lib/useEventFeed";
import type { TimelineEvent } from "@/lib/timeline";
import { server } from "@/test/setup";
import { Timeline } from "./Timeline";

const API = "http://localhost:8000/api/v1";

const event = (seq: number, type: string, payload: Record<string, unknown> = {}): TimelineEvent => ({
  id: String(seq), run_id: "r1", seq, type, payload, created_at: "2026-11-29T10:00:00Z",
});

describe("Timeline", () => {
  it("announces updates politely and draws each step", () => {
    render(
      <Timeline status="live" events={[
        event(1, "run.started"),
        event(2, "tool.started", { tool: "search_financial_tables", step: 1, agent: "research" }),
      ]} />,
    );
    const list = screen.getByRole("list");
    expect(list).toHaveAttribute("aria-live", "polite");
    expect(within(list).getAllByRole("listitem")).toHaveLength(2);
    expect(list).toHaveTextContent("Research agent Searched financial tables");
    expect(screen.getByText("Live")).toBeInTheDocument();
  });

  it("renders a pending Approval with what will change, and approve/reject call back", async () => {
    const decide = vi.fn();
    render(
      <Timeline status="live" onDecide={decide}
        approvals={[{ approval_id: "a1", action: "overwrite_reviewed_value", arguments_summary: "field=Revenue, value=2,67,021", status: "pending", decided_at: null }]}
        events={[event(1, "approval.requested", { approval_id: "a1", action: "overwrite_reviewed_value" })]} />,
    );
    expect(screen.getByText(/What will change/).closest("p")).toHaveTextContent("field=Revenue, value=2,67,021");
    await userEvent.click(screen.getByRole("button", { name: "Approve" }));
    expect(decide).toHaveBeenCalledWith("r1", "a1", "approve");
    await userEvent.click(screen.getByRole("button", { name: "Reject" }));
    expect(decide).toHaveBeenCalledWith("r1", "a1", "reject");
  });
});

function LiveTimeline() {
  const feed = useRunEvents("r1");
  return <Timeline events={feed.events} status={feed.status} />;
}

const frame = (seq: number, type: string, payload: Record<string, unknown> = {}) =>
  `id: ${seq}\nevent: ${type}\ndata: ${JSON.stringify({ run_id: "r1", seq, type, payload, created_at: "" })}\n\n`;

describe("a live timeline", () => {
  it("survives a dropped connection: it resumes where it was, nothing lost, nothing twice", async () => {
    const resumedFrom: (string | null)[] = [];
    let connections = 0;
    server.use(
      http.get(`${API}/agent-runs/r1/events`, ({ request }) => {
        if (!request.headers.get("accept")?.includes("text/event-stream")) {
          return HttpResponse.json({ run_id: "r1", events: [], next_after: 0, finished: connections >= 2 });
        }
        connections++;
        resumedFrom.push(request.headers.get("last-event-id"));
        const body =
          connections === 1
            ? "retry: 10\n\n" + frame(1, "run.started") + frame(2, "tool.started", { tool: "get_financial_fact", step: 1, agent: "research" })
            : frame(3, "tool.completed", { tool: "get_financial_fact", step: 1, agent: "research", ok: true, evidence: 1 }) + frame(4, "run.completed", { status: "completed" });
        return new HttpResponse(body, { headers: { "content-type": "text/event-stream" } });
      }),
    );
    render(<LiveTimeline />);
    await waitFor(() => expect(screen.getByText("Up to date")).toBeInTheDocument(), { timeout: 5_000 });
    expect(resumedFrom).toEqual([null, "2"]);
    const items = within(screen.getByRole("list")).getAllByRole("listitem");
    expect(items.map((li) => li.textContent)).toEqual([
      expect.stringContaining("Started"),
      expect.stringContaining("Looked up a Financial fact"),
      expect.stringContaining("Completed"),
    ]);
    expect(items[1]).toHaveAttribute("data-state", "done");
  });
});
