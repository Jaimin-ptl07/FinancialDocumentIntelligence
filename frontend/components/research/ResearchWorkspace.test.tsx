import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { describe, expect, it, vi } from "vitest";

import { V1, renderWithQuery } from "@/test/render";
import { router, server } from "@/test/setup";
import { ResearchWorkspace } from "./ResearchWorkspace";

vi.mock("@/components/viewer/PdfCanvas", () => ({
  PdfCanvas: ({ page }: { page: number }) => <div data-testid="pdf" data-page={page} />,
}));

const conversation = {
  conversation_id: "cv1", title: "ACME revenue", company_id: null, messages: 2,
  created_at: "2026-11-29T10:00:00Z", updated_at: "2026-11-29T10:01:00Z",
};

const message = (over: Record<string, unknown>) => ({
  message_id: "m", seq: 1, role: "user", kind: "question", text: "", run_id: null, run_status: null,
  claims: [], not_verified: [], citations: [], scope: null, created_at: "2026-11-29T10:00:00Z", ...over,
});

function baseHandlers(messages: unknown[]) {
  server.use(
    http.get(`${V1}/conversations`, () => HttpResponse.json({ conversations: [conversation] })),
    http.get(`${V1}/conversations/cv1`, () => HttpResponse.json(conversation)),
    http.get(`${V1}/conversations/cv1/messages`, () => HttpResponse.json({ conversation_id: "cv1", messages })),
    http.get(`${V1}/conversations/cv1/events`, () => HttpResponse.json({ conversation_id: "cv1", events: [], finished: true })),
    http.get(`${V1}/research`, () => HttpResponse.json({ sessions: [] })),
  );
}

describe("ResearchWorkspace", () => {
  it("starts a Conversation from a first question and opens it", async () => {
    const posted: unknown[] = [];
    baseHandlers([]);
    server.use(
      http.post(`${V1}/conversations`, () => HttpResponse.json(conversation, { status: 201 })),
      http.post(`${V1}/conversations/cv1/messages`, async ({ request }) => {
        posted.push(await request.json());
        return HttpResponse.json({ conversation_id: "cv1", message_id: "m1", run_id: "r1", job_id: "j1", status: "queued" }, { status: 202 });
      }),
    );
    renderWithQuery(<ResearchWorkspace conversationId={null} />);
    await userEvent.type(screen.getByLabelText("Your question"), "How did ACME's revenue change?");
    await userEvent.click(screen.getByRole("button", { name: "Ask" }));
    await waitFor(() => expect(router.push).toHaveBeenCalledWith("/research/cv1"));
    expect(posted).toEqual([{ message: "How did ACME's revenue change?" }]);
  });

  it("renders a clarifying question that can be answered inline", async () => {
    const posted: unknown[] = [];
    baseHandlers([
      message({ message_id: "m1", text: "Which Reliance?", run_id: "r1", run_status: "completed" }),
      message({ message_id: "m2", seq: 2, role: "assistant", kind: "clarification", text: "Did you mean Reliance Industries or Reliance Power?", run_id: "r1" }),
    ]);
    server.use(
      http.post(`${V1}/conversations/cv1/messages`, async ({ request }) => {
        posted.push(await request.json());
        return HttpResponse.json({ conversation_id: "cv1", message_id: "m3", run_id: "r2", job_id: "j2", status: "queued" }, { status: 202 });
      }),
    );
    renderWithQuery(<ResearchWorkspace conversationId="cv1" />);
    const question = await screen.findByRole("article", { name: "A question from FDI" });
    expect(question).toHaveTextContent("Did you mean Reliance Industries or Reliance Power?");
    await userEvent.type(within(question).getByLabelText("Your answer"), "Reliance Industries");
    await userEvent.click(within(question).getByRole("button", { name: "Answer" }));
    await waitFor(() => expect(posted).toEqual([{ message: "Reliance Industries" }]));
  });

  it("lets a running investigation be cancelled", async () => {
    let cancelled = false;
    baseHandlers([message({ message_id: "m1", text: "Why did margin fall?", run_id: "r9", run_status: "running" })]);
    server.use(
      http.post(`${V1}/agent-runs/r9/cancel`, () => {
        cancelled = true;
        return HttpResponse.json({}, { status: 202 });
      }),
    );
    renderWithQuery(<ResearchWorkspace conversationId="cv1" />);
    await userEvent.click(await screen.findByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(cancelled).toBe(true));
  });

  it("opens a cited figure's Evidence beside the answer", async () => {
    baseHandlers([
      message({ message_id: "m1", text: "Revenue?", run_id: "r1", run_status: "completed" }),
      message({
        message_id: "m2", seq: 2, role: "assistant", kind: "answer", text: "Revenue was ₹2,67,021 crore [1].", run_id: "r1",
        claims: [{ claim_id: "k1", text: "Revenue was ₹2,67,021 crore", kind: "figure", evidence_ids: ["ev1"], company_id: "c1",
          concept: "RFOGRS", metric: null, fiscal_year: "FY2025-26", basis: "consolidated", value: "2,67,021", unit: "crore",
          status: "verified", checks: [], reason: null, task_id: null }],
        citations: [{ evidence_id: "ev1", kind: "fact", claims: [1], doc_id: "doc-26", doc_key: "acme.pdf", version: 1, company_id: "c1",
          fiscal_year: "FY2025-26", page: 84, section: "P&L", basis: "consolidated", table_index: 3, row_label: "Revenue",
          column_header: "FY2025-26", chunk_id: null, bounding_regions: [] }],
      }),
    ]);
    server.use(http.get(`${V1}/evidence/ev1`, () => HttpResponse.json({ detail: "not here" }, { status: 404 })));
    renderWithQuery(<ResearchWorkspace conversationId="cv1" />);
    const answer = await screen.findByRole("article", { name: "FDI's answer" });
    await userEvent.click(within(answer).getByRole("button", { name: "Show the Evidence for claim 1" }));
    expect(await screen.findByTestId("pdf")).toHaveAttribute("data-page", "84");
  });

  it("saves the Conversation as a Research session", async () => {
    const created: unknown[] = [];
    baseHandlers([]);
    server.use(
      http.post(`${V1}/research`, async ({ request }) => {
        created.push(await request.json());
        return HttpResponse.json({ research_session_id: "s1", title: "ACME revenue", description: "", status: "active",
          company_id: null, conversation_id: "cv1", created_at: "", updated_at: "" }, { status: 201 });
      }),
    );
    renderWithQuery(<ResearchWorkspace conversationId="cv1" />);
    await userEvent.click(await screen.findByRole("button", { name: "Save as Research session" }));
    await waitFor(() => expect(router.push).toHaveBeenCalledWith("/research/sessions/s1"));
    expect(created).toEqual([{ title: "ACME revenue", description: "", company_id: null, conversation_id: "cv1" }]);
  });
});
