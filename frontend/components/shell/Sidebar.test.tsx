import { screen, waitFor, within } from "@testing-library/react";
import { QueryClientProvider } from "@tanstack/react-query";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { afterEach, describe, expect, it, vi } from "vitest";

import { V1, renderWithQuery } from "@/test/render";
import { router, server, setPathname, setSearchParams } from "@/test/setup";
import { Sidebar } from "./Sidebar";

afterEach(() => {
  localStorage.clear();
  document.documentElement.removeAttribute("data-rail");
  document.documentElement.removeAttribute("data-theme");
});

const sections = () => within(screen.getByRole("navigation", { name: "Sections" }));
const rail = () => document.querySelector("[data-sidebar]");
const admin = () =>
  HttpResponse.json({ env: "local", is_admin: true, prices_as_of: "2026-12-01", known_prices: {}, langfuse_url: null });

describe("Sidebar", () => {
  it("shows an analyst two groups: Analyze and Data", () => {
    renderWithQuery(<Sidebar />);
    const groups = sections().getAllByRole("group");
    expect(groups.map((g) => g.getAttribute("aria-labelledby") && document.getElementById(g.getAttribute("aria-labelledby")!)?.textContent)).toEqual([
      "Analyze",
      "Data",
    ]);
    expect(within(sections().getByRole("group", { name: "Analyze" })).getAllByRole("link").map((a) => a.textContent)).toEqual([
      "Companies",
      "Research",
    ]);
    expect(within(sections().getByRole("group", { name: "Data" })).getAllByRole("link").map((a) => a.textContent)).toEqual([
      "Schemas & Extraction",
      "Audit log",
    ]);
    expect(sections().getAllByRole("link").map((a) => a.getAttribute("href"))).toEqual(["/companies", "/research", "/schemas", "/audit"]);
  });

  it("has no Quality, Costing or other operator entries anywhere", () => {
    renderWithQuery(<Sidebar onSignOut={() => undefined} />);
    for (const gone of [/Quality/, /Costing/, /Filings/, /Add a filing/, /Extraction schema/, /Agent activity/, /Operator/]) {
      expect(screen.queryByText(gone)).not.toBeInTheDocument();
    }
    expect(screen.getAllByRole("link")).toHaveLength(4);
  });

  it("hides the Configure group from non-admins", async () => {
    let asked = 0;
    server.use(
      http.get(`${V1}/admin/llm-registry/context`, () => {
        asked += 1;
        return HttpResponse.json({ detail: "Admins only." }, { status: 403 });
      }),
    );
    renderWithQuery(<Sidebar />);
    await waitFor(() => expect(asked).toBe(1));
    expect(sections().queryByRole("link", { name: "Prompts & models" })).not.toBeInTheDocument();
    expect(sections().queryByRole("group", { name: "Configure" })).not.toBeInTheDocument();
    expect(sections().getAllByRole("link")).toHaveLength(4);
  });

  it("shows an admin Prompts & models, in a Configure group after the others", async () => {
    server.use(http.get(`${V1}/admin/llm-registry/context`, admin));
    setPathname("/prompts");
    renderWithQuery(<Sidebar />);
    const link = await sections().findByRole("link", { name: "Prompts & models" });
    expect(link).toHaveAttribute("href", "/prompts");
    expect(link).toHaveAttribute("aria-current", "page");
    expect(within(sections().getByRole("group", { name: "Configure" })).getAllByRole("link")).toEqual([
      link, sections().getByRole("link", { name: "Processing" }),
    ]);
    expect(sections().getAllByRole("link").map((a) => a.getAttribute("href"))).toEqual([
      "/companies", "/research", "/schemas", "/audit", "/prompts", "/processing",
    ]);
  });

  it("asks once whether the user is an admin, not on every navigation", async () => {
    let asked = 0;
    server.use(
      http.get(`${V1}/admin/llm-registry/context`, () => {
        asked += 1;
        return HttpResponse.json({ detail: "Admins only." }, { status: 403 });
      }),
    );
    const { client, rerender } = renderWithQuery(<Sidebar />);
    await waitFor(() => expect(asked).toBe(1));
    setPathname("/research");
    rerender(<QueryClientProvider client={client}><Sidebar /></QueryClientProvider>);
    await client.refetchQueries({ type: "active", stale: true });
    expect(asked).toBe(1);
  });

  it.each([
    ["a 401", () => HttpResponse.json({ detail: "Session expired." }, { status: 401 }), 1],
    ["a 500", () => HttpResponse.json({ detail: "boom" }, { status: 500 }), 3],
    ["a network error", () => HttpResponse.error(), 3],
  ])("keeps the section hidden when the admin check fails with %s (retrying only a server or network failure)", async (_, reply, tries) => {
    let asked = 0;
    server.use(
      http.get(`${V1}/admin/llm-registry/context`, () => {
        asked += 1;
        return reply();
      }),
    );
    renderWithQuery(<Sidebar />);
    await waitFor(() => expect(asked).toBe(tries), { timeout: 3000 });
    await new Promise((r) => setTimeout(r, 400));
    expect(asked).toBe(tries);
    expect(sections().queryByRole("link", { name: "Prompts & models" })).not.toBeInTheDocument();
  });

  it("shows the section after a transient server error clears on retry", async () => {
    let asked = 0;
    server.use(
      http.get(`${V1}/admin/llm-registry/context`, () => {
        asked += 1;
        return asked === 1 ? HttpResponse.json({ detail: "blip" }, { status: 503 }) : admin();
      }),
    );
    renderWithQuery(<Sidebar />);
    expect(await sections().findByRole("link", { name: "Prompts & models" }, { timeout: 3000 })).toBeInTheDocument();
  });

  it("marks the section the analyst is in, including pages below it", () => {
    setPathname("/schemas/abc");
    renderWithQuery(<Sidebar />);
    expect(sections().getByRole("link", { name: "Schemas & Extraction" })).toHaveAttribute("aria-current", "page");
    expect(sections().getByRole("link", { name: "Companies" })).not.toHaveAttribute("aria-current");
  });

  it("collapses to an icon rail and remembers it, keeping every link's name", async () => {
    // jsdom's matchMedia (test/setup) answers "not wide": below 1280px the
    // sidebar starts as a rail until the analyst chooses.
    renderWithQuery(<Sidebar />);
    expect(rail()).not.toHaveAttribute("data-collapsed");

    await userEvent.click(screen.getByRole("button", { name: "Expand navigation" }));
    expect(rail()).toHaveAttribute("data-collapsed", "false");
    expect(localStorage.getItem("fdi-rail")).toBe("expanded");
    expect(document.documentElement).toHaveAttribute("data-rail", "expanded");

    await userEvent.click(screen.getByRole("button", { name: "Collapse navigation" }));
    expect(rail()).toHaveAttribute("data-collapsed", "true");
    expect(localStorage.getItem("fdi-rail")).toBe("collapsed");
    expect(document.documentElement).toHaveAttribute("data-rail", "collapsed");
    expect(sections().getByRole("link", { name: "Research" })).toBeInTheDocument();
  });

  it("names the Workspace in use and switches by opening Companies filtered to it", async () => {
    server.use(
      http.get(`${V1}/workspaces`, () =>
        HttpResponse.json({ workspaces: [{ id: "w1", name: "Telecom peers" }, { id: "w 2", name: "Banks" }] }),
      ),
    );
    setPathname("/companies");
    setSearchParams("workspace=w1");
    renderWithQuery(<Sidebar />);

    await userEvent.click(await screen.findByRole("button", { name: "Workspace: Telecom peers" }));
    await userEvent.click(screen.getByRole("menuitem", { name: "Banks" }));
    expect(router.push).toHaveBeenCalledWith("/companies?workspace=w%202");
    expect(localStorage.getItem("fdi-workspace")).toBe("w 2");

    setSearchParams("");
    await userEvent.click(screen.getByRole("button", { name: /^Workspace:/ }));
    await userEvent.click(screen.getByRole("menuitem", { name: "All companies" }));
    expect(router.push).toHaveBeenLastCalledWith("/companies");
    expect(localStorage.getItem("fdi-workspace")).toBeNull();
  });

  it("remembers the Workspace away from the Companies page", async () => {
    localStorage.setItem("fdi-workspace", "w1");
    server.use(http.get(`${V1}/workspaces`, () => HttpResponse.json({ workspaces: [{ id: "w1", name: "Telecom peers" }] })));
    setPathname("/research");
    renderWithQuery(<Sidebar />);
    expect(await screen.findByRole("button", { name: "Workspace: Telecom peers" })).toBeInTheDocument();
  });

  it("offers sign-out from the account menu, and Escape closes the menu", async () => {
    const onSignOut = vi.fn();
    renderWithQuery(<Sidebar onSignOut={onSignOut} />);
    const account = screen.getByRole("button", { name: "Account" });

    await userEvent.click(account);
    expect(account).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("menuitem", { name: "Sign out" })).toBeInTheDocument();
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("menu")).not.toBeInTheDocument();
    expect(account).toHaveFocus();

    await userEvent.click(account);
    await userEvent.click(screen.getByRole("menuitem", { name: "Sign out" }));
    expect(onSignOut).toHaveBeenCalledTimes(1);
  });

  it("switches the theme from the account menu", async () => {
    renderWithQuery(<Sidebar />);
    await userEvent.click(screen.getByRole("button", { name: "Account" }));
    await userEvent.click(screen.getByRole("menuitemradio", { name: "Dark" }));
    expect(document.documentElement).toHaveAttribute("data-theme", "dark");
    await userEvent.click(screen.getByRole("button", { name: "Account" }));
    expect(screen.getByRole("menuitemradio", { name: "Dark" })).toHaveAttribute("aria-checked", "true");
    await userEvent.click(screen.getByRole("menuitemradio", { name: "Light" }));
    expect(document.documentElement).toHaveAttribute("data-theme", "light");
  });

  it("sets how figures print from the account menu", async () => {
    renderWithQuery(<Sidebar />);
    await userEvent.click(screen.getByRole("button", { name: "Account" }));
    await userEvent.click(screen.getByRole("menuitemradio", { name: "₹ Million" }));
    expect(JSON.parse(localStorage.getItem("fdi-numbers")!)).toMatchObject({ scale: "million" });
  });
});
