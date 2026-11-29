import { screen, within } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";

import { V1, renderWithQuery } from "@/test/render";
import { server, setPathname } from "@/test/setup";
import { Breadcrumbs } from "./Breadcrumbs";

describe("Breadcrumbs", () => {
  it("links each level above the page and names the Company once known", async () => {
    server.use(
      http.get(`${V1}/companies/c1`, () =>
        HttpResponse.json({ id: "c1", cin: "L32100DL1995PLC070609", name: "Bharti Airtel Limited" }),
      ),
    );
    setPathname("/companies/c1/financials");
    renderWithQuery(<Breadcrumbs />);

    const trail = within(screen.getByRole("navigation", { name: "Breadcrumb" }));
    expect(trail.getByRole("link", { name: "Companies" })).toHaveAttribute("href", "/companies");
    expect(await trail.findByRole("link", { name: "Bharti Airtel Limited" })).toHaveAttribute("href", "/companies/c1");
    const here = trail.getByText("Financial data");
    expect(here).toHaveAttribute("aria-current", "page");
    expect(here.closest("a")).toBeNull();
  });

  it("draws nothing outside the four sections", () => {
    setPathname("/login");
    renderWithQuery(<Breadcrumbs />);
    expect(screen.queryByRole("navigation", { name: "Breadcrumb" })).not.toBeInTheDocument();
  });
});
