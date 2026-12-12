import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { V1, renderWithQuery } from "@/test/render";
import { router, server, setSearchParams } from "@/test/setup";
import { AuditLog } from "./AuditLog";

/** Noon local time `daysAgo` days back, so "Today" is today wherever the
 *  test runs. */
const daysAgo = (n: number, hour = 12) => {
  const d = new Date();
  return new Date(d.getFullYear(), d.getMonth(), d.getDate() - n, hour).toISOString();
};

const event = (over: Record<string, unknown> = {}) => ({
  id: "e1",
  occurred_at: daysAgo(0, 11),
  user_id: "u1",
  user_email: "asha@example.in",
  actor_kind: "user",
  action: "report.uploaded",
  path: "filings",
  subject_type: "report",
  subject_id: "doc-1",
  company_id: "c1",
  workspace_id: null,
  summary: "uploaded ar.pdf as version 1 of ar.pdf",
  details: { filename: "ar.pdf", version: 1 },
  request_id: "req-1",
  source_table: null,
  ...over,
});

const detail = (over: Record<string, unknown> = {}, subject: Record<string, unknown> = {}) => ({
  ...event(over),
  subject: { type: "report", id: "doc-1", exists: true, label: "ar.pdf", attributes: { company_id: "c1" }, ...subject },
  agent_run: null,
  ...("agent_run" in over ? { agent_run: over.agent_run } : {}),
});

type Seen = { url: URL }[];

/** The list endpoint answering `pages` in order (by cursor), recording each
 *  request; companies always answer. */
function serve(pages: { events: unknown[]; next_cursor: string | null; all_users?: boolean }[], seen: Seen = []) {
  server.use(
    http.get(`${V1}/companies`, () => HttpResponse.json({ companies: [{ id: "c1", name: "Acme Ltd" }] })),
    http.get(`${V1}/audit-events`, ({ request }) => {
      const url = new URL(request.url);
      seen.push({ url });
      const cursor = url.searchParams.get("cursor");
      const page = cursor ? pages[Number(cursor)] : pages[0];
      return HttpResponse.json({ all_users: false, ...page });
    }),
  );
  return seen;
}

describe("AuditLog", () => {
  it("lists events grouped by day, with actor, action, linked subject and summary", async () => {
    serve([
      {
        events: [
          event(),
          event({ id: "e2", occurred_at: daysAgo(0, 9), actor_kind: "agent", action: "approval.decided", path: "research",
            subject_type: "agent_approval", subject_id: "a1", company_id: null, summary: "approved the agent's request", details: {} }),
          event({ id: "e3", occurred_at: daysAgo(3), action: "report.deleted", summary: "deleted ar.pdf", subject_id: "doc-2" }),
        ],
        next_cursor: null,
      },
    ]);
    renderWithQuery(<AuditLog />);

    const today = await screen.findByRole("region", { name: "Today" });
    const rows = within(today).getAllByRole("listitem");
    expect(rows).toHaveLength(2);
    // Each entry carries its time: the clock time, the relative time, and the exact moment on hover.
    expect(within(rows[0]).getByText("11:00")).toHaveAttribute("title", expect.stringMatching(/11:00:00/));
    expect(within(rows[0]).getByText("Filings")).toBeInTheDocument();
    expect(within(rows[0]).getByText(/^(\d+ \w+ ago|in \d+ \w+|just now)$/)).toBeInTheDocument();
    expect(within(rows[0]).getByText("asha@example.in")).toBeInTheDocument();
    expect(within(rows[0]).getByText("Uploaded a filing")).toBeInTheDocument();
    expect(within(rows[0]).getByRole("link", { name: "ar.pdf" })).toHaveAttribute("href", "/companies/c1/reports/doc-1");
    expect(within(rows[1]).getByText("Agent for asha@example.in")).toBeInTheDocument();

    const older = screen.getAllByRole("region").find((r) => r !== today && within(r).queryByText("deleted ar.pdf"));
    expect(older).toBeDefined();
    // A deleted filing keeps its name but loses its link.
    expect(within(older!).queryByRole("link")).toBeNull();
    expect(within(older!).getByText("ar.pdf")).toBeInTheDocument();
    // An older day's heading already places it: no relative time under the clock.
    expect(within(older!).queryByText(/ ago$/)).toBeNull();
    expect(screen.getByText("The beginning of the log.")).toBeInTheDocument();
  });

  it("sends the URL's filters to the API and writes changed filters back to the URL", async () => {
    setSearchParams("path=research&company=c1&from=2026-11-01&q=PAT&event=e9");
    const seen = serve([{ events: [], next_cursor: null }]);
    server.use(http.get(`${V1}/audit-events/e9`, () => HttpResponse.json(detail({ id: "e9" }))));
    renderWithQuery(<AuditLog />);

    await screen.findByText("Nothing matches these filters");
    const asked = seen[0].url.searchParams;
    expect(asked.get("path")).toBe("research");
    expect(asked.get("company_id")).toBe("c1");
    expect(asked.get("q")).toBe("PAT");
    expect(asked.get("from")).toBe(new Date(2026, 10, 1).toISOString());
    expect(screen.getByLabelText("Path")).toHaveValue("research");
    expect(screen.getByLabelText("Search")).toHaveValue("PAT");

    await userEvent.selectOptions(screen.getByLabelText("Path"), "schema");
    // A new filter closes the drawer and keeps the other filters.
    expect(router.replace).toHaveBeenLastCalledWith("/audit?path=schema&company=c1&from=2026-11-01&q=PAT", { scroll: false });

    await userEvent.clear(screen.getByLabelText("Search"));
    await userEvent.type(screen.getByLabelText("Search"), "cement");
    await waitFor(() =>
      expect(router.replace).toHaveBeenLastCalledWith("/audit?path=research&company=c1&from=2026-11-01&q=cement&event=e9", { scroll: false }),
    );
  });

  it("loads older events a page at a time, appending to the same day", async () => {
    const seen = serve([
      { events: [event({ id: "e1" })], next_cursor: "1" },
      { events: [event({ id: "e2", occurred_at: daysAgo(0, 8), summary: "an older upload" })], next_cursor: null },
    ]);
    renderWithQuery(<AuditLog />);

    await userEvent.click(await screen.findByRole("button", { name: "Load more" }));
    expect(await screen.findByText("an older upload")).toBeInTheDocument();
    expect(seen.map((s) => s.url.searchParams.get("cursor"))).toEqual([null, "1"]);
    expect(within(screen.getByRole("region", { name: "Today" })).getAllByRole("listitem")).toHaveLength(2);
    expect(screen.queryByRole("button", { name: "Load more" })).toBeNull();
  });

  it("offers the user filter to an admin only", async () => {
    serve([{ events: [event()], next_cursor: null, all_users: false }]);
    const { unmount } = renderWithQuery(<AuditLog />);
    await screen.findByRole("region", { name: "Today" });
    expect(screen.queryByLabelText("User")).toBeNull();
    unmount();

    serve([{ events: [event(), event({ id: "e2", user_id: "u2", user_email: "ravi@example.in" })], next_cursor: null, all_users: true }]);
    renderWithQuery(<AuditLog />);
    const user = await screen.findByLabelText("User");
    expect(within(user).getAllByRole("option").map((o) => o.textContent)).toEqual(["Everyone", "asha@example.in", "ravi@example.in"]);
    await userEvent.selectOptions(user, "u2");
    expect(router.replace).toHaveBeenLastCalledWith("/audit?user=u2", { scroll: false });
  });

  it("drops a shared link's user filter for a non-admin", async () => {
    setSearchParams("user=u2&path=filings");
    serve([{ events: [], next_cursor: null, all_users: false }]);
    renderWithQuery(<AuditLog />);
    await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/audit?path=filings", { scroll: false }));
  });

  it("opens an event's drawer through the URL", async () => {
    serve([{ events: [event()], next_cursor: null }]);
    renderWithQuery(<AuditLog />);
    await userEvent.click(await screen.findByRole("button", { name: /Details: uploaded ar.pdf/ }));
    expect(router.replace).toHaveBeenLastCalledWith("/audit?event=e1", { scroll: false });
  });

  it("offers the Company filter as a searchable picker and writes the choice to the URL", async () => {
    setSearchParams("path=filings");
    serve([{ events: [event()], next_cursor: null }]);
    renderWithQuery(<AuditLog />);
    await screen.findByRole("region", { name: "Today" });
    await userEvent.click(screen.getByRole("combobox", { name: /Company/ }));
    await userEvent.click(await screen.findByRole("option", { name: /Acme Ltd/ }));
    expect(router.replace).toHaveBeenLastCalledWith("/audit?path=filings&company=c1", { scroll: false });
  });

  it("clears every filter at once, from the bar or from the empty state", async () => {
    setSearchParams("path=filings&q=ar");
    serve([{ events: [], next_cursor: null }]);
    renderWithQuery(<AuditLog />);
    await screen.findByText("Nothing matches these filters");
    const clear = screen.getAllByRole("button", { name: /Clear filters/ });
    expect(clear).toHaveLength(2);
    expect(clear[0]).toHaveTextContent("(2)");
    await userEvent.click(clear[1]);
    expect(router.replace).toHaveBeenLastCalledWith("/audit", { scroll: false });
  });

  it("marks the open event on the timeline", async () => {
    setSearchParams("event=e1");
    serve([{ events: [event(), event({ id: "e2", summary: "another upload" })], next_cursor: null }]);
    server.use(http.get(`${V1}/audit-events/e1`, () => HttpResponse.json(detail())));
    renderWithQuery(<AuditLog />);
    const rows = within(await screen.findByRole("region", { name: "Today" })).getAllByRole("listitem");
    expect(rows[0]).toHaveAttribute("aria-current", "true");
    expect(rows[1]).not.toHaveAttribute("aria-current");
  });

  it("shows loading, then an error with a way to retry", async () => {
    let calls = 0;
    server.use(
      http.get(`${V1}/companies`, () => HttpResponse.json({ companies: [] })),
      http.get(`${V1}/audit-events`, () => {
        calls += 1;
        return calls === 1
          ? HttpResponse.json({ detail: "database unavailable" }, { status: 503 })
          : HttpResponse.json({ events: [], next_cursor: null, all_users: false });
      }),
    );
    renderWithQuery(<AuditLog />);
    expect(screen.getByLabelText("Loading the audit log")).toBeInTheDocument();
    expect(await screen.findByText(/database unavailable/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("Nothing recorded yet")).toBeInTheDocument();
  });

  describe("export", () => {
    const created: string[] = [];
    beforeEach(() => {
      created.length = 0;
      URL.createObjectURL = vi.fn(() => {
        created.push("blob:1");
        return "blob:1";
      });
      URL.revokeObjectURL = vi.fn();
      vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined);
    });
    afterEach(() => vi.restoreAllMocks());

    it("downloads the current filter as CSV and says when it was cut short", async () => {
      setSearchParams("path=filings&q=ar");
      const asked: URL[] = [];
      serve([{ events: [event()], next_cursor: null }]);
      server.use(
        http.get(`${V1}/audit-events/export`, ({ request }) => {
          asked.push(new URL(request.url));
          return new HttpResponse("id,occurred_at\n", {
            headers: { "content-type": "text/csv", "x-audit-truncated": "true" },
          });
        }),
      );
      renderWithQuery(<AuditLog />);
      await screen.findByRole("region", { name: "Today" });
      await userEvent.click(screen.getByRole("button", { name: "Export CSV" }));

      expect(await screen.findByRole("status")).toHaveTextContent(/stopped at the API's limit/);
      expect(asked[0].searchParams.get("format")).toBe("csv");
      expect(asked[0].searchParams.get("path")).toBe("filings");
      expect(asked[0].searchParams.get("q")).toBe("ar");
      expect(created).toEqual(["blob:1"]);
    });
  });
});

describe("AuditLog drawer", () => {
  const openEvent = (body: ReturnType<typeof detail>, extra: Parameters<typeof server.use> = []) => {
    setSearchParams("event=e1");
    serve([{ events: [], next_cursor: null }]);
    server.use(http.get(`${V1}/audit-events/e1`, () => HttpResponse.json(body)), ...extra);
    renderWithQuery(<AuditLog />);
    return screen.findByRole("dialog", { name: "Audit event" });
  };

  const run = {
    run_id: "r1", status: "completed", graph: "supervisor", request: "What was Acme's PAT?", intent: null,
    company_id: "c1", conversation_id: "conv-1", api_job_id: null, stop_reason: null, error: null,
    cancel_requested: false, budget: {},
    usage: { steps: 4, dispatches: 2, tool_calls: 3, input_tokens: 1000, output_tokens: 200, llm_calls: 2, cost_inr: 1.5, duration_s: 12 },
    result: { answer: "Acme's PAT was ₹10 crore.", claims: [], citations: [], not_verified: [] },
    approvals: [], last_event_seq: 1, dispatch_version: 1, correlation_id: "c",
    created_at: daysAgo(0), started_at: daysAgo(0), finished_at: daysAgo(0),
  };
  const runSummary = {
    id: "r1", exists: true, status: "completed", request: "What was Acme's PAT?", conversation_id: "conv-1",
    company_id: "c1", steps: 4, tool_calls: 3, input_tokens: 1000, output_tokens: 200,
    created_at: daysAgo(0), finished_at: daysAgo(0), events_path: "/api/v1/agent-runs/r1/events",
    approvals: [{ approval_id: "a1", action: "run_extraction", arguments_summary: "cells=4", status: "approved",
      decided_by_email: "asha@example.in", decided_at: daysAgo(0), note: "Only the FY25 filing" }],
  };
  const runEndpoints = [
    http.get(`${V1}/agent-runs/r1`, () => HttpResponse.json(run)),
    http.get(`${V1}/agent-runs/r1/tasks`, () => HttpResponse.json({ tasks: [] })),
    http.get(`${V1}/agent-runs/r1/events`, () => HttpResponse.json({ run_id: "r1", events: [], next_after: 0, finished: true })),
  ];
  const question = detail(
    { action: "conversation.message_posted", path: "research", subject_type: "conversation", subject_id: "conv-1",
      summary: "asked: What was Acme's PAT?", details: { agent_run_id: "r1", question: "What was Acme's PAT?", company_ids: ["c1"] },
      agent_run: runSummary },
    { type: "conversation", id: "conv-1", label: "Acme PAT", attributes: { company_id: "c1" } },
  );

  it("shows a research run: question, scope, Approvals with who and when, and the run itself", async () => {
    const drawer = await openEvent(question, runEndpoints);
    expect(await within(drawer).findByText("Scope: Acme Ltd")).toBeInTheDocument();
    expect(within(drawer).getByRole("link", { name: "Acme PAT" })).toHaveAttribute("href", "/research/conv-1");
    const approvals = within(drawer).getByRole("region", { name: "Approvals" });
    expect(within(approvals).getByText("Approved")).toBeInTheDocument();
    expect(within(approvals).getByText(/asha@example.in ·/)).toBeInTheDocument();
    expect(within(approvals).getByText("Only the FY25 filing")).toBeInTheDocument();
    expect(await within(drawer).findByText("₹1.50")).toBeInTheDocument();
    expect(within(drawer).getByText("Acme's PAT was ₹10 crore.")).toBeInTheDocument();
    expect(within(drawer).getByRole("region", { name: "Plan, tasks and tool calls" })).toBeInTheDocument();
  });

  it("falls back to the audit summary when the run itself is not the viewer's", async () => {
    const drawer = await openEvent(question, [
      http.get(`${V1}/agent-runs/r1`, () => HttpResponse.json({ detail: "agent run r1 not found" }, { status: 404 })),
    ]);
    expect(await within(drawer).findByText(/visible only to the Invitee who started it/)).toBeInTheDocument();
    expect(within(drawer).getByText("1,200")).toBeInTheDocument();
  });

  it("shows an Extraction run's schema, version, filings and counts", async () => {
    const drawer = await openEvent(
      detail(
        { action: "extraction_run.started", path: "extraction", subject_type: "extraction_run", subject_id: "run-9", company_id: null,
          summary: "started an Extraction run of Standard v3 over 2 Report(s)",
          details: { schema_id: "sc1", version: 3, report_ids: ["doc-1", "doc-2"], field_ids: null } },
        { type: "extraction_run", id: "run-9", label: "Extraction run run-9",
          attributes: { status: "completed", counts: { cells: 40, reused: 12 }, schema_id: "sc1", schema_version: 3 } },
      ),
    );
    expect(await within(drawer).findByText("v3")).toBeInTheDocument();
    expect(within(drawer).getByRole("region", { name: "Filings (2)" })).toBeInTheDocument();
    expect(within(drawer).getByText("40")).toBeInTheDocument();
    expect(within(drawer).getByText("every Field")).toBeInTheDocument();
  });

  it("shows a schema publish as the diff to the previous version", async () => {
    const asked: URL[] = [];
    const drawer = await openEvent(
      detail(
        { action: "schema.published", path: "schema", subject_type: "extraction_schema", subject_id: "sc1", company_id: null,
          summary: "published version 3 of Standard", details: { version: 3, field_count: 12, notes: "adds EBITDA" } },
        { type: "extraction_schema", id: "sc1", label: "Standard", attributes: {} },
      ),
      [
        http.get(`${V1}/extraction-schemas/sc1/versions/3/diff`, ({ request }) => {
          asked.push(new URL(request.url));
          return HttpResponse.json({
            from_version: 2, to_version: 3,
            added: [{ field_id: "f1", name: "EBITDA" }], removed: [{ field_id: "f2", name: "Old field" }],
            changed: [{ field_id: "f3", name: "PAT", changed: ["unit"] }],
          });
        }),
      ],
    );
    const changes = await within(drawer).findByRole("list", { name: "Field changes" });
    // Each line is signed as well as toned: + added, − removed, ~ changed.
    const lines = within(changes).getAllByRole("listitem").map((li) => li.textContent);
    expect(lines).toEqual(["−Old fieldremoved", "+EBITDAadded", "~PATchanged: unit"]);
    expect(within(drawer).getByText("1 added, 1 removed, 1 changed")).toBeInTheDocument();
    expect(asked[0].searchParams.get("against")).toBe("2");
    expect(within(drawer).getByRole("link", { name: "Standard" })).toHaveAttribute("href", "/schemas/sc1");
  });

  it("shows a filing's link change as before and after, naming the Companies", async () => {
    const drawer = await openEvent(
      detail({ action: "report.link_corrected", summary: "corrected the Company of Report ar.pdf",
        details: { company_id: ["c2", "c1"] } }),
      [http.get(`${V1}/companies`, () =>
        HttpResponse.json({ companies: [{ id: "c1", name: "Acme Ltd" }, { id: "c2", name: "Beta Ltd" }] }))],
    );
    const table = await within(drawer).findByRole("table", { name: "Before and after" });
    const row = within(table).getByRole("row", { name: /Company/ });
    await waitFor(() => expect(within(row).getByText("Beta Ltd")).toBeInTheDocument());
    expect(within(row).getByText("Acme Ltd")).toBeInTheDocument();
    // Before is marked −, after is marked +: colour is not the only signal.
    const [before, after] = within(row).getAllByRole("cell");
    expect(before).toHaveTextContent("−Beta Ltd");
    expect(after).toHaveTextContent("+Acme Ltd");
  });

  it("shows any other event's recorded fields readably, without inventing a diff", async () => {
    const drawer = await openEvent(
      detail(
        { action: "workspace.company_added", path: "filings", subject_type: "workspace", subject_id: "w1",
          summary: "added Acme Ltd to Peers", details: { name: "Peers", company_ids: ["c1", "c2"], limits: { max_rows: 5 }, _internal: "x" } },
        { type: "workspace", id: "w1", label: "Peers", attributes: {} },
      ),
    );
    const details = await within(drawer).findByRole("region", { name: "Details" });
    expect(within(details).getByText("Company ids")).toBeInTheDocument();
    expect(within(details).getByText("c1, c2")).toBeInTheDocument();
    expect(within(details).getByText("Max rows:")).toBeInTheDocument();
    expect(within(details).queryByText(/_internal|\{/)).toBeNull();
    expect(within(drawer).queryByRole("table")).toBeNull();
  });

  it("shows an error with a retry when the event does not load", async () => {
    let calls = 0;
    setSearchParams("event=e1");
    serve([{ events: [], next_cursor: null }]);
    server.use(
      http.get(`${V1}/audit-events/e1`, () => {
        calls += 1;
        return calls === 1 ? HttpResponse.json({ detail: "event store unavailable" }, { status: 503 }) : HttpResponse.json(detail());
      }),
    );
    renderWithQuery(<AuditLog />);
    const drawer = await screen.findByRole("dialog", { name: "Audit event" });
    expect(await within(drawer).findByText(/event store unavailable/)).toBeInTheDocument();
    await userEvent.click(within(drawer).getByRole("button", { name: "Try again" }));
    expect(await within(drawer).findByText("uploaded ar.pdf as version 1 of ar.pdf")).toBeInTheDocument();
  });

  it("keeps a gone subject's label without a dead link", async () => {
    const drawer = await openEvent(
      detail({ action: "report.uploaded" }, { exists: false, label: null, attributes: {} }),
    );
    expect(await within(drawer).findByText("(no longer exists)")).toBeInTheDocument();
    const entity = within(within(drawer).getByRole("region", { name: "Event" })).getByText("Entity").nextElementSibling as HTMLElement;
    expect(entity).toHaveTextContent("Filing: ar.pdf (no longer exists)");
    expect(within(drawer).queryByRole("link", { name: "ar.pdf" })).toBeNull();
  });

  it("closes through the URL, keeping the filters", async () => {
    setSearchParams("path=filings&event=e1");
    serve([{ events: [], next_cursor: null }]);
    server.use(http.get(`${V1}/audit-events/e1`, () => HttpResponse.json(detail())));
    renderWithQuery(<AuditLog />);
    const drawer = await screen.findByRole("dialog", { name: "Audit event" });
    await userEvent.click(within(drawer).getByRole("button", { name: /close/i }));
    expect(router.replace).toHaveBeenLastCalledWith("/audit?path=filings", { scroll: false });
  });
});

describe("AuditLog deep link (/audit?run=)", () => {
  it("opens the event that started the run", async () => {
    setSearchParams("run=r1");
    const seen = serve([{ events: [], next_cursor: null }]);
    server.use(
      http.get(`${V1}/audit-events/e7`, () =>
        HttpResponse.json(detail({ id: "e7", action: "conversation.message_posted", summary: "asked: margins?",
          details: { question: "margins?" }, agent_run: { id: "r1", exists: false } }))),
    );
    server.use(
      http.get(`${V1}/audit-events`, ({ request }) => {
        const url = new URL(request.url);
        seen.push({ url });
        return HttpResponse.json({
          all_users: false, next_cursor: null,
          events: url.searchParams.get("agent_run_id") === "r1"
            ? [event({ id: "e8", action: "approval.decided" }), event({ id: "e7", action: "conversation.message_posted" })]
            : [],
        });
      }),
    );
    renderWithQuery(<AuditLog />);
    const drawer = await screen.findByRole("dialog", { name: "Agent run" });
    expect(await within(drawer).findByText("asked: margins?")).toBeInTheDocument();
    expect(within(drawer).getByText("This Agent run no longer exists.")).toBeInTheDocument();
  });

  it("still shows a run that has no Audit event (a legacy /ask run)", async () => {
    setSearchParams("run=r1");
    serve([{ events: [], next_cursor: null }]);
    server.use(
      http.get(`${V1}/agent-runs/r1`, () => HttpResponse.json({
        run_id: "r1", status: "completed", graph: "ask", request: "Legacy question", intent: null, company_id: null,
        conversation_id: null, api_job_id: null, stop_reason: null, error: null, cancel_requested: false, budget: {},
        usage: { steps: 1, dispatches: 0, tool_calls: 0, input_tokens: 10, output_tokens: 5, llm_calls: 1, cost_inr: 0.01, duration_s: 2 },
        result: null, approvals: [], last_event_seq: 0, dispatch_version: 1, correlation_id: "c",
        created_at: daysAgo(9), started_at: daysAgo(9), finished_at: daysAgo(9),
      })),
      http.get(`${V1}/agent-runs/r1/tasks`, () => HttpResponse.json({ tasks: [] })),
      http.get(`${V1}/agent-runs/r1/events`, () => HttpResponse.json({ run_id: "r1", events: [], next_after: 0, finished: true })),
    );
    renderWithQuery(<AuditLog />);
    const drawer = await screen.findByRole("dialog", { name: "Agent run" });
    expect(await within(drawer).findByText("Legacy question")).toBeInTheDocument();
  });
});
