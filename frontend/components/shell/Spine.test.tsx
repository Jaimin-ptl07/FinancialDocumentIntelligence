import { screen } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";

import { V1, renderWithQuery } from "@/test/render";
import { server, setPathname, setSearchParams } from "@/test/setup";
import { Spine } from "./Spine";

describe("Spine", () => {
  it("puts Companies first, then research, schemas and agent activity", () => {
    renderWithQuery(<Spine />);
    const links = screen.getAllByRole("link").map((a) => a.getAttribute("href"));
    expect(links.slice(0, 4)).toEqual(["/companies", "/research", "/schemas", "/activity"]);
  });

  it("keeps the document-centric screens as operator views", () => {
    renderWithQuery(<Spine />);
    expect(screen.getByRole("link", { name: "Filings" })).toHaveAttribute("href", "/documents");
    expect(screen.getByRole("link", { name: "Add a filing" })).toHaveAttribute("href", "/ingest");
    expect(screen.getByRole("link", { name: "Extraction schema" })).toHaveAttribute("href", "/schema");
    expect(screen.getByRole("link", { name: "Quality" })).toHaveAttribute("href", "/analytics");
    expect(screen.getByRole("link", { name: "Costing" })).toHaveAttribute("href", "/costing");
  });

  it("exposes the rail as a navigation landmark", () => {
    renderWithQuery(<Spine />);
    expect(screen.getByRole("navigation", { name: "Sections" })).toBeInTheDocument();
  });

  it("marks the destination the analyst is currently on, and only it", () => {
    setPathname("/schemas/abc");
    renderWithQuery(<Spine />);
    expect(screen.getByRole("link", { name: "Schema builder" })).toHaveAttribute("aria-current", "page");
    // /schema is a different screen; a prefix match must not light it.
    expect(screen.getByRole("link", { name: "Extraction schema" })).not.toHaveAttribute("aria-current");
  });

  it("offers Workspaces as a filter on the Companies list", async () => {
    server.use(
      http.get(`${V1}/workspaces`, () =>
        HttpResponse.json({ workspaces: [{ id: "w1", name: "Telecom peers" }] }),
      ),
    );
    setPathname("/companies");
    setSearchParams("workspace=w1");
    renderWithQuery(<Spine />);
    const link = await screen.findByRole("link", { name: "Telecom peers" });
    expect(link).toHaveAttribute("href", "/companies?workspace=w1");
    expect(link).toHaveAttribute("aria-current", "page");
  });
});
