import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";

import type { AuditEvent } from "@/lib/api/schema";
import { V1, renderWithQuery } from "@/test/render";
import { server } from "@/test/setup";
import { CompanyActivity, changeSummary } from "./CompanyActivity";

const event = (over: Partial<AuditEvent>): AuditEvent => ({
  id: "e1", action: "report.uploaded", actor_kind: "user", company_id: "c1", details: {},
  occurred_at: "2026-12-10T09:30:00Z", path: "filings", request_id: null, source_table: null,
  subject_id: "d26", subject_type: "report", summary: "uploaded acme-2026.pdf into a Company as version 1",
  user_email: "asha@example.com", user_id: "u1", workspace_id: null, ...over,
});

describe("CompanyActivity", () => {
  it("shows what happened to the Company's data: what, who and when, each leading to its audit entry", async () => {
    const asked: (string | null)[] = [];
    server.use(
      http.get(`${V1}/audit-events`, ({ request }) => {
        asked.push(new URL(request.url).searchParams.get("company_id"));
        return HttpResponse.json({
          all_users: false,
          next_cursor: null,
          events: [
            event({}),
            event({
              id: "e2", action: "extraction_run.started", actor_kind: "agent", path: "extraction", summary: "",
              occurred_at: "2026-12-09T09:30:00Z",
            }),
          ],
        });
      }),
    );
    renderWithQuery(<CompanyActivity companyId="c1" />);

    const upload = await screen.findByRole("link", { name: "Uploaded acme-2026.pdf into a Company as version 1" });
    expect(upload).toHaveAttribute("href", "/audit?company=c1&event=e1");
    const item = within(upload.closest("li")!);
    expect(item.getByText("asha@example.com")).toBeInTheDocument();
    expect(item.getByText("Reports")).toBeInTheDocument();
    expect(item.getByText(/ago|yesterday|last/)).toHaveAttribute("datetime", "2026-12-10T09:30:00Z");

    // An event with no sentence of its own is named by its action; an agent is said to be one.
    const run = within(screen.getByRole("link", { name: "Started an Extraction run" }).closest("li")!);
    expect(run.getByText("Agent for asha@example.com")).toBeInTheDocument();

    expect(asked).toEqual(["c1"]);
    expect(screen.getByText(/These are your own actions/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open in audit log" })).toHaveAttribute("href", "/audit?company=c1");
  });

  it("lists the manual changes to the Company's record, with who made each", async () => {
    server.use(
      http.get(`${V1}/audit-events`, () => HttpResponse.json({ all_users: true, next_cursor: null, events: [] })),
      http.get(`${V1}/companies/c1/changes`, () =>
        HttpResponse.json({
          changes: [
            { action: "create", at: "2026-11-01T08:00:00Z", invitee_id: "u1", invitee_email: "asha@example.com", detail: { name: "Acme", cin: "L17110MH1973PLC019786" } },
            { action: "update", at: "2026-12-02T08:00:00Z", invitee_id: "u2", invitee_email: "ravi@example.com", detail: { sector: [null, "Oil & gas"] } },
            { action: "add_identifier", at: "2026-12-03T08:00:00Z", invitee_id: "u2", invitee_email: "ravi@example.com", detail: { type: "nse_symbol", value: "ACME" } },
          ],
        }),
      ),
    );
    renderWithQuery(<CompanyActivity companyId="c1" />);
    await userEvent.click(await screen.findByRole("button", { name: "Record changes" }));

    const items = await screen.findAllByRole("listitem");
    // Newest first.
    expect(items.map((li) => li.textContent)).toEqual([
      expect.stringContaining("Added an identifier nse symbol: ACME"),
      expect.stringContaining("Updated the company's details sector set to Oil & gas"),
      expect.stringContaining("Created the company name: Acme; cin: L17110MH1973PLC019786"),
    ]);
    expect(items[1]).toHaveTextContent("ravi@example.com");
  });

  it("reads a correction as before and after", () => {
    const change = (detail: Record<string, unknown>) =>
      changeSummary({ action: "update", at: "", invitee_id: "", invitee_email: "", detail });
    expect(change({ name: ["Acme", "Acme Limited"] })).toBe("name changed from Acme to Acme Limited");
    expect(change({ sector: ["Oil & gas", null] })).toBe("sector cleared (was Oil & gas)");
  });

  it("invites a look at the Reports when nothing has happened yet", async () => {
    server.use(http.get(`${V1}/audit-events`, () => HttpResponse.json({ all_users: true, next_cursor: null, events: [] })));
    renderWithQuery(<CompanyActivity companyId="c1" />);
    expect(await screen.findByText("Nothing has happened here yet")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Go to reports" })).toHaveAttribute("href", "/companies/c1/reports");
  });

  it("pages to older activity, and says what failed with a retry", async () => {
    let calls = 0;
    server.use(
      http.get(`${V1}/audit-events`, ({ request }) => {
        calls += 1;
        if (calls === 1) return HttpResponse.json({ detail: "the log is unavailable" }, { status: 503 });
        const cursor = new URL(request.url).searchParams.get("cursor");
        return HttpResponse.json(
          cursor
            ? { all_users: true, next_cursor: null, events: [event({ id: "e0", summary: "created Company Acme", occurred_at: "2026-11-01T08:00:00Z" })] }
            : { all_users: true, next_cursor: "older", events: [event({})] },
        );
      }),
    );
    renderWithQuery(<CompanyActivity companyId="c1" />);
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("the log is unavailable");
    await userEvent.click(within(alert).getByRole("button", { name: "Try again" }));
    await userEvent.click(await screen.findByRole("button", { name: "Show older activity" }));
    expect(await screen.findByRole("link", { name: "Created Company Acme" })).toBeInTheDocument();
  });
});
