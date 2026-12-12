import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { afterEach, describe, expect, it } from "vitest";

import { V1, renderWithQuery } from "@/test/render";
import { router, server, setPathname } from "@/test/setup";
import { AppShell } from "./AppShell";

afterEach(() => {
  localStorage.clear();
  document.documentElement.removeAttribute("data-rail");
  document.documentElement.removeAttribute("data-theme");
});

function serveSearch() {
  const asked: string[] = [];
  server.use(
    http.get(`${V1}/companies`, ({ request }) => {
      const q = new URL(request.url).searchParams.get("q") ?? "";
      asked.push(q);
      const all = [
        { id: "c1", name: "Tata Consultancy Services", cin: "L22210MH1995PLC084781", sector: "IT services", report_count: 3, latest_fiscal_year: 2026, last_activity_at: null },
        { id: "c2", name: "Bharti Airtel", cin: "L74899HR1995PLC095967", sector: "Telecom", report_count: 2, latest_fiscal_year: 2025, last_activity_at: null },
      ];
      // The server matches tickers too: "TCS" finds Tata Consultancy Services.
      const hit = (name: string) => !q || name.toLowerCase().includes(q.toLowerCase()) || (q.toLowerCase() === "tcs" && name.startsWith("Tata"));
      return HttpResponse.json({ companies: all.filter((c) => hit(c.name)) });
    }),
    http.get(`${V1}/conversations`, () =>
      HttpResponse.json({
        conversations: [
          { conversation_id: "v1", title: "TCS revenue growth over three years", company_id: "c1", company_ids: ["c1"], messages: 4, created_at: "2026-12-10T10:00:00Z", updated_at: "2026-12-11T10:00:00Z" },
        ],
        next_cursor: null,
      }),
    ),
  );
  return asked;
}

const palette = () => screen.findByRole("dialog", { name: "Search and jump to" });

describe("AppShell", () => {
  it("frames the page with the sidebar, the breadcrumbs and a way to skip to the content", () => {
    setPathname("/audit");
    renderWithQuery(<AppShell><p>the page</p></AppShell>);
    expect(screen.getByRole("navigation", { name: "Sections" })).toBeInTheDocument();
    expect(within(screen.getByRole("navigation", { name: "Breadcrumb" })).getByText("Audit log")).toHaveAttribute("aria-current", "page");
    expect(screen.getByRole("link", { name: "Skip to content" })).toHaveAttribute("href", "#main");
    expect(within(screen.getByRole("main")).getByText("the page")).toBeInTheDocument();
  });

  it("opens the command palette from the top bar and jumps to a Company found by its ticker", async () => {
    const asked = serveSearch();
    renderWithQuery(<AppShell><p>the page</p></AppShell>);
    await userEvent.click(screen.getByRole("button", { name: "Search and jump to" }));
    const dialog = within(await palette());
    expect(await dialog.findByRole("option", { name: /Bharti Airtel/ })).toBeInTheDocument();

    await userEvent.type(dialog.getByRole("combobox"), "TCS");
    await waitFor(() => expect(asked).toContain("TCS"));
    await waitFor(() => expect(dialog.queryByRole("option", { name: /Bharti Airtel/ })).not.toBeInTheDocument());
    await userEvent.click(dialog.getByRole("option", { name: /Tata Consultancy Services/ }));
    expect(router.push).toHaveBeenCalledWith("/companies/c1");
    expect(screen.queryByRole("dialog", { name: "Search and jump to" })).not.toBeInTheDocument();
  });

  it("lists recent research, the sections and the actions before anything is typed", async () => {
    serveSearch();
    renderWithQuery(<AppShell><p>the page</p></AppShell>);
    await userEvent.keyboard("{Control>}k{/Control}");
    const dialog = within(await palette());
    expect(await dialog.findByRole("option", { name: /TCS revenue growth/ })).toBeInTheDocument();
    for (const name of [/Start new research/, /Switch to dark theme/, /^Companies$/, /^Audit log$/]) {
      expect(dialog.getByRole("option", { name })).toBeInTheDocument();
    }
    expect(dialog.queryByRole("option", { name: /Prompts & models/ })).not.toBeInTheDocument();
  });

  it("switches the theme from the palette", async () => {
    serveSearch();
    renderWithQuery(<AppShell><p>the page</p></AppShell>);
    await userEvent.keyboard("{Control>}k{/Control}");
    await userEvent.click(await within(await palette()).findByRole("option", { name: /Switch to dark theme/ }));
    expect(document.documentElement).toHaveAttribute("data-theme", "dark");
  });

  it("says so when nothing matches", async () => {
    serveSearch();
    renderWithQuery(<AppShell><p>the page</p></AppShell>);
    await userEvent.keyboard("{Control>}k{/Control}");
    const dialog = within(await palette());
    server.use(http.get(`${V1}/conversations`, () => HttpResponse.json({ conversations: [], next_cursor: null })));
    await userEvent.type(dialog.getByRole("combobox"), "zzzz");
    expect(await dialog.findByText(/Nothing matches/)).toBeInTheDocument();
  });

  it("starts new research on N, and shows the shortcut list on ?", async () => {
    renderWithQuery(<AppShell><p>the page</p></AppShell>);
    await userEvent.keyboard("n");
    expect(router.push).toHaveBeenCalledWith("/research");
    await userEvent.keyboard("?");
    const help = within(await screen.findByRole("dialog", { name: "Keyboard shortcuts" }));
    expect(help.getByText("Search and jump to anything")).toBeInTheDocument();
    expect(help.getByText("Start new research")).toBeInTheDocument();
  });

  it("focuses the page's own search on /, or opens the palette when the page has none", async () => {
    serveSearch();
    const { unmount } = renderWithQuery(
      <AppShell>
        <input aria-label="Find a company" data-page-search="" />
      </AppShell>,
    );
    // jsdom lays nothing out; give the field a box so it counts as on screen.
    const field = screen.getByLabelText("Find a company");
    field.getClientRects = () => [{ width: 10, height: 10 }] as unknown as DOMRectList;
    await userEvent.keyboard("/");
    expect(field).toHaveFocus();
    expect(field).toHaveValue("");
    unmount();

    renderWithQuery(<AppShell><p>the page</p></AppShell>);
    await userEvent.keyboard("/");
    expect(await palette()).toBeInTheDocument();
  });

  it("leaves the shortcuts alone while the analyst is typing", async () => {
    renderWithQuery(
      <AppShell>
        <input aria-label="Notes" />
      </AppShell>,
    );
    await userEvent.type(screen.getByLabelText("Notes"), "n/?[[");
    expect(screen.getByLabelText("Notes")).toHaveValue("n/?[");
    expect(router.push).not.toHaveBeenCalled();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("collapses the sidebar on [", async () => {
    renderWithQuery(<AppShell><p>the page</p></AppShell>);
    await userEvent.keyboard("[[");
    expect(document.documentElement).toHaveAttribute("data-rail", "expanded");
    await userEvent.keyboard("[[");
    expect(document.documentElement).toHaveAttribute("data-rail", "collapsed");
  });
});
