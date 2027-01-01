import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { describe, expect, it, vi } from "vitest";

import { V1, renderWithQuery } from "@/test/render";
import { router, server } from "@/test/setup";
import { financialsHref } from "./ChatMessage";
import { groupConversations, historyGroup } from "./ConversationList";
import { ResearchChat, pairTurns } from "./ResearchChat";
import { fiscalYearOptions, recentFiscalYears, suggestedPrompts } from "./prompts";

vi.mock("@/components/viewer/PdfCanvas", () => ({
  PdfCanvas: ({ page }: { page: number }) => <div data-testid="pdf" data-page={page} />,
}));

const conversation = {
  conversation_id: "cv1", title: "ACME revenue", company_id: "c1", company_ids: ["c1"], messages: 2,
  created_at: "2026-11-29T10:00:00Z", updated_at: "2026-11-29T10:01:00Z",
};

const message = (over: Record<string, unknown>) => ({
  message_id: "m", seq: 1, role: "user", kind: "question", text: "", run_id: null, run_status: null,
  claims: [], not_verified: [], citations: [], scope: null, created_at: "2026-11-29T10:00:00Z", ...over,
});

const claim = {
  claim_id: "k1", text: "Revenue was ₹2,67,021 crore", kind: "figure", evidence_ids: ["ev1"], company_id: "c1",
  concept: "RFOGRS", metric: null, fiscal_year: "FY2025-26", basis: "consolidated", value: "2,67,021", unit: "crore",
  status: "verified", checks: [], reason: null, task_id: null,
};
const citation = {
  evidence_id: "ev1", kind: "fact", claims: [1], doc_id: "doc-26", doc_key: "acme.pdf", version: 1, company_id: "c1",
  fiscal_year: "FY2025-26", page: 84, section: "P&L", basis: "consolidated", table_index: 3, row_label: "Revenue",
  column_header: "FY2025-26", chunk_id: null, bounding_regions: [],
};
const stored = message({
  message_id: "m2", seq: 2, role: "assistant", kind: "answer", text: "Revenue was ₹2,67,021 crore [1].", run_id: "r1",
  claims: [claim], citations: [citation],
  not_verified: [{ claim_id: "k2", text: "Margin was 99%", status: "unsupported", reason: "no Evidence states it" }],
});

/** One SSE frame per event, as the backend writes them. */
const sse = (events: Record<string, unknown>[]) =>
  events.map((e) => `id: ${e.id}\nevent: ${e.type}\ndata: ${JSON.stringify(e)}\n\n`).join("");

const event = (seq: number, type: string, payload: Record<string, unknown>, run_id = "r1") => ({
  id: `${run_id}:${seq}`, run_id, seq, type, payload, created_at: "2026-11-29T10:00:01Z",
});

function handlers(messages: unknown[], streamed: Record<string, unknown>[] = []) {
  server.use(
    http.get(`${V1}/conversations`, () => HttpResponse.json({ conversations: [conversation], next_cursor: null })),
    http.get(`${V1}/conversations/cv1`, () => HttpResponse.json(conversation)),
    http.get(`${V1}/companies`, () =>
      HttpResponse.json({
        companies: [
          { id: "c1", cin: "L1", name: "ACME", report_count: 2, latest_fiscal_year: "FY2025-26", last_activity_at: null },
          { id: "c2", cin: "L2", name: "BETA", report_count: 1, latest_fiscal_year: "FY2025-26", last_activity_at: null },
        ],
      }),
    ),
    http.get(`${V1}/companies/c1/reports`, () =>
      HttpResponse.json({ reports: [{ fiscal_year: "FY2025-26" }, { fiscal_year: "FY2024-25" }] }),
    ),
    http.get(`${V1}/companies/c1`, () => HttpResponse.json({ id: "c1", cin: "L1", name: "ACME" })),
    http.get(`${V1}/companies/c2`, () => HttpResponse.json({ id: "c2", cin: "L2", name: "BETA" })),
    http.get(`${V1}/evidence/ev1`, () => HttpResponse.json({ detail: "not here" }, { status: 404 })),
    http.get(`${V1}/conversations/cv1/messages`, () => HttpResponse.json({ conversation_id: "cv1", messages })),
    http.get(`${V1}/conversations/cv1/events`, ({ request }) =>
      (request.headers.get("accept") ?? "").includes("text/event-stream")
        ? new HttpResponse(sse(streamed), { headers: { "content-type": "text/event-stream" } })
        : HttpResponse.json({ conversation_id: "cv1", events: [], finished: true }),
    ),
    http.get(`${V1}/research`, () => HttpResponse.json({ sessions: [] })),
  );
}

describe("ResearchChat", () => {
  it("starts a scoped Conversation from a suggested question, which fills the composer and the scope without sending", async () => {
    const created: unknown[] = [];
    const posted: unknown[] = [];
    handlers([]);
    server.use(
      http.post(`${V1}/conversations`, async ({ request }) => {
        created.push(await request.json());
        return HttpResponse.json(conversation, { status: 201 });
      }),
      http.post(`${V1}/conversations/cv1/messages`, async ({ request }) => {
        posted.push(await request.json());
        return HttpResponse.json({ conversation_id: "cv1", message_id: "m1", run_id: "r1", job_id: "j1", status: "queued", title: "x" }, { status: 202 });
      }),
    );
    renderWithQuery(<ResearchChat conversationId={null} initialCompanyId="c1" />);
    // `?company=` pre-scopes it, and the composer is ready to type in.
    expect(await screen.findByRole("heading", { name: "Ask about ACME" })).toBeInTheDocument();
    expect(screen.getByLabelText("Your question")).toHaveFocus();
    // The card says what it will set, from the Fiscal years on file.
    const card = await screen.findByRole("button", { name: /Borrowings and finance costs.*Sets FY2024-25 and FY2025-26, consolidated/ });
    await userEvent.click(card);
    expect(screen.getByLabelText("Your question")).toHaveValue(
      "What were total borrowings and finance costs in the latest fiscal year, and how did they change from the year before?",
    );
    expect(screen.getByRole("button", { name: "Scope: ACME, FY2024-25, FY2025-26, consolidated" })).toBeInTheDocument();
    // Nothing is sent until the reader sends it.
    expect(created).toEqual([]);
    await userEvent.type(screen.getByLabelText("Your question"), "{Enter}");
    await waitFor(() => expect(router.push).toHaveBeenCalledWith("/research/cv1"));
    expect(created).toEqual([{ company_ids: ["c1"] }]);
    expect(posted).toEqual([
      {
        message: "What were total borrowings and finance costs in the latest fiscal year, and how did they change from the year before?",
        context: { basis: "consolidated", fiscal_years: ["FY2024-25", "FY2025-26"] },
      },
    ]);
  });

  it("sends a typed question with no context when the scope is not narrowed", async () => {
    const posted: unknown[] = [];
    handlers([]);
    server.use(
      http.post(`${V1}/conversations`, () => HttpResponse.json(conversation, { status: 201 })),
      http.post(`${V1}/conversations/cv1/messages`, async ({ request }) => {
        posted.push(await request.json());
        return HttpResponse.json({ conversation_id: "cv1", message_id: "m1", run_id: "r1", job_id: "j1", status: "queued", title: "x" }, { status: 202 });
      }),
    );
    renderWithQuery(<ResearchChat conversationId={null} />);
    expect(await screen.findByRole("heading", { name: "Ask about the filed Reports" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Scope: All companies" })).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Your question"), "What was revenue?{Enter}");
    await waitFor(() => expect(posted).toEqual([{ message: "What was revenue?" }]));
  });

  it("sends a first question again with the key it had, so it starts once", async () => {
    const keys: (string | null)[] = [];
    handlers([]);
    server.use(
      http.post(`${V1}/conversations`, ({ request }) => {
        keys.push(request.headers.get("idempotency-key"));
        return HttpResponse.json(conversation, { status: 201 });
      }),
      http.post(`${V1}/conversations/cv1/messages`, ({ request }) => {
        keys.push(request.headers.get("idempotency-key"));
        return keys.length === 2
          ? HttpResponse.error()
          : HttpResponse.json({ conversation_id: "cv1", message_id: "m1", run_id: "r1", job_id: "j1", status: "queued", title: "x" }, { status: 202 });
      }),
    );
    renderWithQuery(<ResearchChat conversationId={null} />);
    await userEvent.type(await screen.findByLabelText("Your question"), "What was revenue?{Enter}");
    await waitFor(() => expect(keys).toHaveLength(2));
    await screen.findByRole("alert");
    await userEvent.type(screen.getByLabelText("Your question"), "{Enter}");
    await waitFor(() => expect(keys).toHaveLength(4));
    expect(keys[0]).toBeTruthy();
    expect(new Set(keys).size).toBe(1);
  });

  it("opens the scope for a comparison that still needs its Companies", async () => {
    handlers([]);
    renderWithQuery(<ResearchChat conversationId={null} />);
    await userEvent.click(await screen.findByRole("button", { name: /Compare two companies/ }));
    expect(await screen.findByRole("dialog", { name: "Research scope" })).toBeInTheDocument();
    expect(screen.getByLabelText("Your question")).toHaveValue(
      "Compare revenue from operations and profit after tax for the companies in scope in the latest fiscal year.",
    );
  });

  it("streams an answer as being written, then shows the stored, cited answer", async () => {
    let completed = false;
    const question = message({ message_id: "m1", text: "Revenue?", run_id: "r1", run_status: "running" });
    server.use(
      http.get(`${V1}/conversations/cv1/messages`, () =>
        HttpResponse.json({ conversation_id: "cv1", messages: completed ? [{ ...question, run_status: "completed" }, stored] : [question] }),
      ),
    );
    handlers([question], [
      event(1, "run.started", {}),
      event(2, "answer.delta", { answer_id: "a1", index: 0, count: 2, kind: "answer", text: "Revenue was " }),
      event(3, "answer.delta", { answer_id: "a1", index: 1, count: 2, kind: "answer", text: "₹2,67,021 crore [1]." }),
    ]);
    // The default handler for messages registered by `handlers` must not win.
    server.use(
      http.get(`${V1}/conversations/cv1/messages`, () =>
        HttpResponse.json({ conversation_id: "cv1", messages: completed ? [{ ...question, run_status: "completed" }, stored] : [question] }),
      ),
    );
    const { client } = renderWithQuery(<ResearchChat conversationId="cv1" />);
    const writing = await screen.findByRole("article", { name: "FDI's answer, being written" });
    expect(writing).toHaveTextContent("Revenue was ₹2,67,021 crore [1].");
    // Not yet a fact: no reference mark to open, nothing marked verified.
    expect(within(writing).queryByRole("button", { name: /source 1/ })).toBeNull();
    expect(within(writing).queryByText("Verified")).toBeNull();
    expect(within(writing).queryByRole("region", { name: "Verified claims" })).toBeNull();
    expect(within(writing).getByText(/nothing here is marked verified/)).toHaveAttribute("role", "status");
    // While it answers, the composer offers Stop.
    expect(screen.getByRole("button", { name: "Stop" })).toBeInTheDocument();

    completed = true;
    await client.invalidateQueries({ queryKey: ["messages", "cv1"] });
    const answer = await screen.findByRole("article", { name: "FDI's answer" });
    const unverified = within(answer).getByRole("region", { name: "Could not verify" });
    expect(unverified).toHaveTextContent("Margin was 99%");
    expect(unverified).toHaveTextContent("no Evidence states it");
    expect(within(within(answer).getByRole("region", { name: "Verified claims" })).getByText("Verified")).toBeInTheDocument();
    await userEvent.click(within(answer).getByRole("button", { name: "₹2,67,021 crore, verified, source 1" }));
    expect(await screen.findByTestId("pdf")).toHaveAttribute("data-page", "84");
    const pane = screen.getByRole("complementary", { name: "Evidence" });
    // The pane names the table cell the citation points at, and the chip shows it is the open one.
    expect(within(pane).getByText("Revenue, FY2025-26 (table 3)")).toBeInTheDocument();
    expect(within(answer).getByRole("button", { name: "₹2,67,021 crore, verified, source 1" })).toHaveAttribute("aria-pressed", "true");
    // Escape closes it.
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("complementary", { name: "Evidence" })).toBeNull();
  });

  it("replaces the stream with the message answer.completed carries, before any refetch", async () => {
    const question = message({ message_id: "m1", text: "Revenue?", run_id: "r1", run_status: "running" });
    handlers([question], [
      event(1, "answer.delta", { answer_id: "a1", index: 0, count: 1, kind: "answer", text: "Revenue was ₹2,67,021 crore [1]." }),
      event(2, "answer.completed", { message_id: "m2", kind: "answer", verified: 1, message: stored }),
      event(3, "run.completed", { status: "completed" }),
    ]);
    renderWithQuery(<ResearchChat conversationId="cv1" />);
    const answer = await screen.findByRole("article", { name: "FDI's answer" });
    expect(within(answer).getByRole("button", { name: "₹2,67,021 crore, verified, source 1" })).toBeInTheDocument();
    expect(screen.queryByRole("article", { name: "FDI's answer, being written" })).toBeNull();
  });

  it("stops a running investigation", async () => {
    let cancelled = false;
    handlers([message({ message_id: "m1", text: "Why did margin fall?", run_id: "r9", run_status: "running" })]);
    server.use(
      http.post(`${V1}/agent-runs/r9/cancel`, () => {
        cancelled = true;
        return HttpResponse.json({}, { status: 202 });
      }),
    );
    renderWithQuery(<ResearchChat conversationId="cv1" />);
    await userEvent.click(await screen.findByRole("button", { name: /Stop/ }));
    await waitFor(() => expect(cancelled).toBe(true));
  });

  it("asks for an Approval inline, in the reply, and sends the decision with its note", async () => {
    const decided: unknown[] = [];
    handlers(
      [message({ message_id: "m1", text: "Extract capex for ACME", run_id: "r1", run_status: "awaiting_approval" })],
      [
        event(1, "run.started", {}),
        event(2, "task.started", { task_id: "t", specialist: "extraction", agent: "extraction", title: "Extract capex", key: "t1" }),
        event(3, "approval.requested", {
          approval_id: "ap1", action: "run_extraction", summary: "cells=40, reports=2, threshold=20",
          reason: "This extraction reads 40 values, more than the 20 FDI reads without asking.",
          impact: "40 values to read from 2 Reports, about one model call each.",
          tool: "run_extraction", agent: "extraction", call_id: "c1", task_id: "t",
        }),
      ],
    );
    server.use(
      http.post(`${V1}/agent-runs/r1/approvals/ap1`, async ({ request }) => {
        decided.push(await request.json());
        return HttpResponse.json({}, { status: 202 });
      }),
    );
    renderWithQuery(<ResearchChat conversationId="cv1" />);
    const card = await screen.findByRole("region", { name: "Approval: Run an extraction" });
    // Inline in the reply, not in a side panel; there is no Activity panel.
    expect(card.closest("article")).not.toBeNull();
    expect(screen.queryByRole("button", { name: "Activity" })).toBeNull();
    await userEvent.type(within(card).getByLabelText(/Note/), "Fine for this filing");
    await userEvent.click(within(card).getByRole("button", { name: "Approve" }));
    await waitFor(() => expect(decided).toEqual([{ decision: "approve", note: "Fine for this filing" }]));
  });

  it("rebuilds a finished run's activity collapsed, from its persisted events", async () => {
    handlers(
      [
        message({ message_id: "m1", text: "Revenue?", run_id: "r1", run_status: "completed" }),
        stored,
      ],
      [
        { ...event(1, "run.started", {}), created_at: "2026-11-29T10:00:00Z" },
        event(2, "task.started", { task_id: "t", specialist: "research", agent: "research", title: "Find revenue" }),
        event(3, "tool.started", { tool: "get_financial_fact", step: 1, call_id: "c1", task_id: "t", args: "concept=RFOGRS" }),
        event(4, "tool.completed", { tool: "get_financial_fact", step: 1, call_id: "c1", task_id: "t", args: "concept=RFOGRS", ok: true, duration_ms: 40, evidence: 1, preview: "value: 267021" }),
        event(5, "answer.completed", { message_id: "m2", kind: "answer", message: stored }),
        { ...event(6, "run.completed", { status: "completed" }), created_at: "2026-11-29T10:00:42Z" },
      ],
    );
    renderWithQuery(<ResearchChat conversationId="cv1" />);
    const toggle = await screen.findByRole("button", { name: /Worked for 42s, 1 task, 1 tool call/ });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    await userEvent.click(toggle);
    expect(screen.getByRole("button", { name: /Looked up a Financial fact/ })).toHaveTextContent("concept=RFOGRS");
  });

  it("answers a clarifying question inline", async () => {
    const posted: unknown[] = [];
    handlers([
      message({ message_id: "m1", text: "Which Reliance?", run_id: "r1", run_status: "completed" }),
      message({ message_id: "m2", seq: 2, role: "assistant", kind: "clarification", text: "Reliance Industries or Reliance Power?", run_id: "r1" }),
    ]);
    server.use(
      http.post(`${V1}/conversations/cv1/messages`, async ({ request }) => {
        posted.push(await request.json());
        return HttpResponse.json({ conversation_id: "cv1", message_id: "m3", run_id: "r2", job_id: "j2", status: "queued" }, { status: 202 });
      }),
    );
    renderWithQuery(<ResearchChat conversationId="cv1" />);
    const q = await screen.findByRole("article", { name: "A question from FDI" });
    await userEvent.type(within(q).getByLabelText("Your answer"), "Reliance Industries");
    await userEvent.click(within(q).getByRole("button", { name: "Answer" }));
    await waitFor(() => expect(posted).toEqual([{ message: "Reliance Industries" }]));
  });

  it("labels a Company FDI holds no Reports for apart from an out-of-scope question (#136)", async () => {
    handlers([
      message({ message_id: "m1", text: "Revenue of Zebra?", run_id: "r1", run_status: "completed" }),
      message({ message_id: "m2", seq: 2, role: "assistant", kind: "refusal", run_id: "r1",
        text: 'FDI holds no Reports for a company called "Zebra".', scope: { unknown_company: "Zebra" } }),
      message({ message_id: "m3", seq: 3, text: "Weather in Pune?", run_id: "r2", run_status: "completed" }),
      message({ message_id: "m4", seq: 4, role: "assistant", kind: "refusal", run_id: "r2",
        text: "FDI answers questions from the filed Reports it holds; this question is not one the Reports can answer." }),
    ]);
    renderWithQuery(<ResearchChat conversationId="cv1" />);
    const noReports = await screen.findByText(/no Reports for a company called "Zebra"/);
    expect(noReports.parentElement).toHaveTextContent("No Reports for this company");
    expect(noReports.parentElement).not.toHaveTextContent("Out of scope");
    const outOfScope = await screen.findByText(/not one the Reports can answer/);
    expect(outOfScope.parentElement).toHaveTextContent("Out of scope");
  });

  it("re-scopes the Conversation from the composer", async () => {
    const patched: unknown[] = [];
    handlers([]);
    server.use(
      http.get(`${V1}/companies`, () =>
        HttpResponse.json({ companies: [{ id: "c1", cin: "L1", name: "ACME" }, { id: "c2", cin: "L2", name: "BETA" }] }),
      ),
      http.patch(`${V1}/conversations/cv1`, async ({ request }) => {
        patched.push(await request.json());
        return HttpResponse.json({ ...conversation, company_ids: ["c1", "c2"] });
      }),
    );
    renderWithQuery(<ResearchChat conversationId="cv1" />);
    await userEvent.click(await screen.findByRole("button", { name: /Scope: ACME/ }));
    await userEvent.click(await screen.findByLabelText("BETA"));
    await waitFor(() => expect(patched).toEqual([{ company_ids: ["c1", "c2"] }]));
  });
});

describe("a stored answer", () => {
  const question = message({ message_id: "m1", text: "Revenue of ACME and BETA?", run_id: "r1", run_status: "completed" });

  it("draws a comparison table from comparable verified figures, each cell a citation", async () => {
    const beta = { ...claim, claim_id: "k3", text: "BETA's revenue was ₹1,10,000 crore", company_id: "c2", value: "1,10,000", evidence_ids: ["ev2"] };
    const compared = message({
      message_id: "m2", seq: 2, role: "assistant", kind: "answer", run_id: "r1",
      text: "ACME reported ₹2,67,021 crore [1] against BETA's ₹1,10,000 crore [2].",
      claims: [claim, beta],
      citations: [citation, { ...citation, evidence_id: "ev2", claims: [2], company_id: "c2", doc_id: "doc-b", page: 61 }],
    });
    handlers([question, compared]);
    server.use(http.get(`${V1}/evidence/ev2`, () => HttpResponse.json({ detail: "not here" }, { status: 404 })));
    renderWithQuery(<ResearchChat conversationId="cv1" />);
    const answer = await screen.findByRole("article", { name: "FDI's answer" });
    const table = within(answer).getByRole("figure", { name: /Comparison: Revenue from operations, crore, consolidated/ });
    await waitFor(() => expect(within(table).getByRole("rowheader", { name: "BETA" })).toBeInTheDocument());
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows.map((r) => r.textContent)).toEqual(["ACME2,67,0211", "BETA1,10,0002"]);
    await userEvent.click(within(table).getByRole("button", { name: "1,10,000, verified, source 2" }));
    expect(await screen.findByTestId("pdf")).toHaveAttribute("data-page", "61");
  });

  it("draws no table when the Claims are not comparable", async () => {
    handlers([question, stored]);
    renderWithQuery(<ResearchChat conversationId="cv1" />);
    const answer = await screen.findByRole("article", { name: "FDI's answer" });
    expect(within(answer).queryByRole("figure")).toBeNull();
  });

  it("copies the answer with its numbered sources, links to Financials, and asks again", async () => {
    const posted: unknown[] = [];
    const writeText = vi.fn().mockResolvedValue(undefined);
    handlers([question, stored]);
    server.use(
      http.post(`${V1}/conversations/cv1/messages`, async ({ request }) => {
        posted.push(await request.json());
        return HttpResponse.json({ conversation_id: "cv1", message_id: "m3", run_id: "r2", job_id: "j2", status: "queued" }, { status: 202 });
      }),
    );
    renderWithQuery(<ResearchChat conversationId="cv1" />);
    const actions = await screen.findByRole("group", { name: "Answer actions" });
    // user-event installs its own clipboard; spy on the one the app will call.
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    await userEvent.click(within(actions).getByRole("button", { name: "Copy" }));
    expect(writeText).toHaveBeenCalledWith(
      "Revenue was ₹2,67,021 crore [1].\n\n## Sources\n\n1. Revenue was ₹2,67,021 crore (acme.pdf, FY2025-26, consolidated, page 84, Revenue, FY2025-26)\n",
    );
    expect(within(actions).getByRole("button", { name: "Copied" })).toBeInTheDocument();
    expect(within(actions).getByRole("link", { name: "Open in Financials" })).toHaveAttribute(
      "href", "/companies/c1/financials?concept=RFOGRS",
    );
    // Export offers Markdown and CSV.
    await userEvent.click(within(actions).getByRole("button", { name: "Export" }));
    expect(await screen.findByRole("menuitem", { name: "Answer as Markdown" })).toBeInTheDocument();
    expect(screen.getByRole("menuitem", { name: "Verified figures as CSV" })).toBeInTheDocument();
    await userEvent.keyboard("{Escape}");
    // There is no feedback endpoint, so there is no feedback control.
    expect(within(actions).queryByRole("button", { name: /feedback|helpful|thumbs/i })).toBeNull();
    // "Ask again" re-asks the same question as a new turn.
    await userEvent.click(within(actions).getByRole("button", { name: "Ask again" }));
    await waitFor(() => expect(posted).toEqual([{ message: "Revenue of ACME and BETA?" }]));
  });

  it("shows why a run failed, with Retry and Resume", async () => {
    handlers(
      [message({ message_id: "m1", text: "Revenue?", run_id: "r1", run_status: "failed" })],
      [
        event(1, "run.started", {}),
        event(2, "run.failed", { error: "TimeoutError: the model did not answer in 120s" }),
      ],
    );
    renderWithQuery(<ResearchChat conversationId="cv1" />);
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("The run failed");
    expect(alert).toHaveTextContent("TimeoutError: the model did not answer in 120s");
    expect(within(alert).getByRole("button", { name: "Retry" })).toBeInTheDocument();
    expect(within(alert).getByRole("button", { name: "Resume" })).toBeInTheDocument();
  });

  it("resumes a run that failed again with another key, and one whose answer was lost only once", async () => {
    handlers(
      [message({ message_id: "m1", text: "Revenue?", run_id: "r1", run_status: "failed" })],
      [event(1, "run.started", {}), event(2, "run.failed", { error: "TimeoutError" })],
    );
    let run = { run_id: "r1", status: "failed", dispatch_version: 1 };
    const keys: (string | null)[] = [];
    server.use(
      http.get(`${V1}/agent-runs/r1`, () => HttpResponse.json(run)),
      http.post(`${V1}/agent-runs/r1/resume`, ({ request }) => {
        keys.push(request.headers.get("idempotency-key"));
        return HttpResponse.error();
      }),
    );
    renderWithQuery(<ResearchChat conversationId="cv1" />);
    const press = async () => userEvent.click(await screen.findByRole("button", { name: "Resume" }));
    await press();
    await waitFor(() => expect(keys).toHaveLength(1));
    await press();
    await waitFor(() => expect(keys).toHaveLength(2));
    expect(keys[1]).toBe(keys[0]);
    run = { ...run, dispatch_version: 2 };
    await press();
    await waitFor(() => expect(keys).toHaveLength(3));
    expect(keys[2]).not.toBe(keys[0]);
  });

  it("asks the same question with another key once the Companies have changed", async () => {
    handlers([]);
    const keys: (string | null)[] = [];
    let companies = ["c1"];
    server.use(
      http.get(`${V1}/conversations/cv1`, () => HttpResponse.json({ ...conversation, company_ids: companies })),
      http.post(`${V1}/conversations/cv1/messages`, ({ request }) => {
        keys.push(request.headers.get("idempotency-key"));
        return HttpResponse.error();
      }),
    );
    const { client } = renderWithQuery(<ResearchChat conversationId="cv1" />);
    await screen.findByRole("button", { name: "Scope: ACME" });
    await userEvent.type(screen.getByLabelText("Your question"), "What was revenue?{Enter}");
    await waitFor(() => expect(keys).toHaveLength(1));
    companies = ["c2"];
    await client.invalidateQueries({ queryKey: ["conversation", "cv1"] });
    await screen.findByRole("button", { name: "Scope: BETA" });
    await userEvent.type(screen.getByLabelText("Your question"), "{Enter}");
    await waitFor(() => expect(keys).toHaveLength(2));
    expect(keys[1]).not.toBe(keys[0]);
  });

  it("says a Conversation did not load, with the server's reason, and tries again", async () => {
    let fail = true;
    handlers([question, stored]);
    server.use(
      http.get(`${V1}/conversations/cv1/messages`, () =>
        fail
          ? HttpResponse.json({ detail: "The conversation store is unavailable." }, { status: 503 })
          : HttpResponse.json({ conversation_id: "cv1", messages: [question, stored] }),
      ),
    );
    renderWithQuery(<ResearchChat conversationId="cv1" />);
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("This conversation did not load");
    expect(alert).toHaveTextContent("The conversation store is unavailable.");
    fail = false;
    await userEvent.click(within(alert).getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("article", { name: "FDI's answer" })).toBeInTheDocument();
    expect(screen.queryByText("This conversation did not load")).toBeNull();
  });

  it("opens and closes the Conversation list from its button", async () => {
    handlers([question, stored]);
    renderWithQuery(<ResearchChat conversationId="cv1" />);
    const toggle = await screen.findByRole("button", { name: "Show conversations" });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    await userEvent.click(toggle);
    expect(screen.getByRole("button", { name: "Hide conversations" })).toHaveAttribute("aria-expanded", "true");
    expect(await screen.findByRole("link", { name: /ACME revenue/ })).toBeVisible();
  });
});

describe("thread helpers", () => {
  it("replaces a failure notice with the answer a resumed run gave", () => {
    const turns = pairTurns([
      message({ message_id: "q1", run_id: "r1" }) as never,
      message({ message_id: "f1", role: "assistant", kind: "failure", run_id: "r1" }) as never,
      message({ message_id: "a1", role: "assistant", kind: "answer", run_id: "r1" }) as never,
    ]);
    expect(turns.map((t) => [t.question?.message_id, t.answer?.message_id ?? null])).toEqual([["q1", "a1"]]);
  });

  it("pairs each question with its reply by run", () => {
    const turns = pairTurns([
      message({ message_id: "q1", run_id: "r1" }) as never,
      message({ message_id: "q2", run_id: "r2" }) as never,
      message({ message_id: "a1", role: "assistant", kind: "answer", run_id: "r1" }) as never,
    ]);
    expect(turns.map((t) => [t.question?.message_id, t.answer?.message_id ?? null])).toEqual([
      ["q1", "a1"],
      ["q2", null],
    ]);
  });

  it("suggests questions that state the scope they set, from the Fiscal years on file", () => {
    const prompts = suggestedPrompts(["FY2025-26", "FY2024-25", "FY2023-24", "FY2022-23"]);
    expect(prompts.map((p) => p.id)).toEqual(["revenue-growth", "margin", "borrowings", "segments", "compare"]);
    expect(prompts[0].context).toEqual({ fiscalYears: ["FY2025-26", "FY2024-25", "FY2023-24"], basis: null });
    expect(prompts[0].sets).toBe("Sets FY2023-24 to FY2025-26");
    expect(prompts[2].sets).toBe("Sets FY2024-25 and FY2025-26, consolidated");
    expect(prompts[4].needsCompanies).toBe(2);
    // With no filings to read the years from, a prompt sets none and says so.
    expect(suggestedPrompts([])[0]).toMatchObject({ context: { fiscalYears: [], basis: null }, sets: "Keeps every fiscal year" });
  });

  it("reads Fiscal years however they are spelled, newest first", () => {
    expect(fiscalYearOptions(["2024-25", "FY2025-26", "FY2025-26", null, "Q3", 2024])).toEqual(["FY2025-26", "FY2024-25", "FY2023-24"]);
    expect(recentFiscalYears([2025, "FY2025-26", null], 3)).toEqual(["FY2025-26", "FY2024-25", "FY2023-24"]);
    expect(recentFiscalYears([])).toEqual([]);
  });

  it("links to Financials only for one Company with a concept", () => {
    const entry = (company_id: string | null, concept: string | null) => ({ n: 1, claim: { ...claim, company_id, concept } as never, citations: [] });
    expect(financialsHref([entry("c1", "RFOGRS")])).toBe("/companies/c1/financials?concept=RFOGRS");
    expect(financialsHref([entry("c1", "RFOGRS"), entry("c2", "RFOGRS")])).toBeNull();
    expect(financialsHref([entry("c1", null)])).toBeNull();
    expect(financialsHref([])).toBeNull();
  });

  it("groups history into Today, Last 7 days and Older", () => {
    const now = new Date(2026, 10, 29, 12, 0);
    expect(historyGroup(new Date(2026, 10, 29, 8).toISOString(), now)).toBe("Today");
    expect(historyGroup(new Date(2026, 10, 25).toISOString(), now)).toBe("Last 7 days");
    expect(historyGroup(new Date(2026, 9, 1).toISOString(), now)).toBe("Older");
    const groups = groupConversations(
      [
        { ...conversation, conversation_id: "a", updated_at: new Date(2026, 10, 29, 9).toISOString() },
        { ...conversation, conversation_id: "b", updated_at: new Date(2026, 10, 27).toISOString() },
        { ...conversation, conversation_id: "c", updated_at: new Date(2026, 8, 1).toISOString() },
      ],
      now,
    );
    expect(groups.map((g) => [g.group, g.items.map((c) => c.conversation_id)])).toEqual([
      ["Today", ["a"]],
      ["Last 7 days", ["b"]],
      ["Older", ["c"]],
    ]);
  });
});
