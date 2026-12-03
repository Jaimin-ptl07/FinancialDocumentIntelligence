import { screen, waitFor, within } from "@testing-library/react";
import { QueryClientProvider } from "@tanstack/react-query";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { afterEach, describe, expect, it, vi } from "vitest";

import { V1, renderWithQuery } from "@/test/render";
import { router, server, setPathname, setSearchParams } from "@/test/setup";
import { Spine } from "./Spine";

afterEach(() => {
  localStorage.clear();
});

const sections = () => within(screen.getByRole("navigation", { name: "Sections" }));

describe("Spine", () => {
  it("shows exactly the four sections, in order", () => {
    renderWithQuery(<Spine />);
    const links = sections().getAllByRole("link");
    expect(links.map((a) => a.textContent)).toEqual([
      "▦Companies",
      "◎Research",
      "▤Schemas & Extraction",
      "☰Audit log",
    ]);
    expect(links.map((a) => a.getAttribute("href"))).toEqual(["/companies", "/research", "/schemas", "/audit"]);
  });

  it("has no Quality, Costing or other operator entries anywhere", () => {
    renderWithQuery(<Spine onSignOut={() => undefined} />);
    for (const gone of [/Quality/, /Costing/, /Filings/, /Add a filing/, /Extraction schema/, /Agent activity/, /Operator/]) {
      expect(screen.queryByText(gone)).not.toBeInTheDocument();
    }
    // Every link in the rail is one of the four sections.
    expect(screen.getAllByRole("link")).toHaveLength(4);
  });

  it("hides the section for non-admins", async () => {
    let asked = 0;
    server.use(
      http.get(`${V1}/admin/llm-registry/context`, () => {
        asked += 1;
        return HttpResponse.json({ detail: "Admins only." }, { status: 403 });
      }),
    );
    renderWithQuery(<Spine />);
    await waitFor(() => expect(asked).toBe(1));
    expect(sections().queryByRole("link", { name: "Prompts & models" })).not.toBeInTheDocument();
    expect(sections().getAllByRole("link")).toHaveLength(4);
  });

  it("shows Prompts & models to an admin, after the four sections", async () => {
    server.use(
      http.get(`${V1}/admin/llm-registry/context`, () =>
        HttpResponse.json({ env: "local", is_admin: true, prices_as_of: "2026-12-01", known_prices: {}, langfuse_url: null }),
      ),
    );
    setPathname("/prompts");
    renderWithQuery(<Spine />);
    const link = await sections().findByRole("link", { name: "Prompts & models" });
    expect(link).toHaveAttribute("href", "/prompts");
    expect(link).toHaveAttribute("aria-current", "page");
    expect(sections().getAllByRole("link").map((a) => a.getAttribute("href"))).toEqual([
      "/companies", "/research", "/schemas", "/audit", "/prompts",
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
    const { client, rerender } = renderWithQuery(<Spine />);
    await waitFor(() => expect(asked).toBe(1));
    setPathname("/research");
    rerender(<QueryClientProvider client={client}><Spine /></QueryClientProvider>);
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
    renderWithQuery(<Spine />);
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
        return asked === 1
          ? HttpResponse.json({ detail: "blip" }, { status: 503 })
          : HttpResponse.json({ env: "local", is_admin: true, prices_as_of: "2026-12-01", known_prices: {}, langfuse_url: null });
      }),
    );
    renderWithQuery(<Spine />);
    expect(await sections().findByRole("link", { name: "Prompts & models" }, { timeout: 3000 })).toBeInTheDocument();
  });

  it("marks the section the analyst is in, including pages below it", () => {
    setPathname("/schemas/abc");
    renderWithQuery(<Spine />);
    expect(sections().getByRole("link", { name: "Schemas & Extraction" })).toHaveAttribute("aria-current", "page");
    expect(sections().getByRole("link", { name: "Companies" })).not.toHaveAttribute("aria-current");
  });

  it("collapses to glyphs and remembers it, keeping every link's name", async () => {
    // jsdom's matchMedia (test/setup) answers "not wide": a tablet, where the
    // rail starts collapsed until the analyst chooses.
    renderWithQuery(<Spine />);
    expect(document.querySelector(".spine")).not.toHaveAttribute("data-collapsed");

    await userEvent.click(screen.getByRole("button", { name: "Expand navigation" }));
    expect(document.querySelector(".spine")).toHaveAttribute("data-collapsed", "false");
    expect(localStorage.getItem("fdi-rail")).toBe("expanded");

    await userEvent.click(screen.getByRole("button", { name: "Collapse navigation" }));
    expect(document.querySelector(".spine")).toHaveAttribute("data-collapsed", "true");
    expect(localStorage.getItem("fdi-rail")).toBe("collapsed");
    expect(sections().getByRole("link", { name: "Research" })).toBeInTheDocument();
  });

  it("switches Workspace by opening Companies filtered to it", async () => {
    server.use(
      http.get(`${V1}/workspaces`, () =>
        HttpResponse.json({ workspaces: [{ id: "w1", name: "Telecom peers" }] }),
      ),
    );
    setPathname("/companies");
    setSearchParams("workspace=w1");
    renderWithQuery(<Spine />);

    const select = await screen.findByRole("combobox", { name: "Workspace" });
    expect(select).toHaveValue("w1");
    await userEvent.selectOptions(select, "");
    expect(router.push).toHaveBeenCalledWith("/companies");
  });

  it("offers sign-out from the account menu, and Escape closes the menu", async () => {
    const onSignOut = vi.fn();
    renderWithQuery(<Spine onSignOut={onSignOut} />);
    const account = screen.getByRole("button", { name: "Account" });

    await userEvent.click(account);
    expect(account).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("menuitem", { name: "Sign out" })).toHaveFocus();
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("menu")).not.toBeInTheDocument();
    expect(account).toHaveFocus();

    await userEvent.click(account);
    await userEvent.click(screen.getByRole("menuitem", { name: "Sign out" }));
    expect(onSignOut).toHaveBeenCalledTimes(1);
  });

  it("toggles the theme", async () => {
    renderWithQuery(<Spine />);
    await userEvent.click(screen.getByRole("button", { name: "Switch to dark mode" }));
    expect(document.documentElement).toHaveAttribute("data-theme", "dark");
    await userEvent.click(screen.getByRole("button", { name: "Switch to light mode" }));
    expect(document.documentElement).toHaveAttribute("data-theme", "light");
    document.documentElement.removeAttribute("data-theme");
  });
});
