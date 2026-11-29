import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";

import { companySummary } from "@/test/fixtures";
import { V1, renderWithQuery } from "@/test/render";
import { router, server, setSearchParams } from "@/test/setup";
import CompaniesPage from "./page";

const ril = companySummary({
  id: "c-ril", cin: "L17110MH1973PLC019786", name: "Reliance Industries Limited", sector: "Oil & gas",
  report_count: 3, latest_fiscal_year: "FY2024-25", last_activity_at: "2026-11-20T09:00:00Z",
});
const tcs = companySummary({
  id: "c-tcs", cin: "L22210MH1995PLC084781", name: "Tata Consultancy Services Limited", sector: "IT services",
  report_count: 1, latest_fiscal_year: "FY2025-26", last_activity_at: "2026-11-28T09:00:00Z",
});
const noWorkspaces = http.get(`${V1}/workspaces`, () => HttpResponse.json({ workspaces: [] }));

describe("Companies", () => {
  it("lists every Company and finds one by any name or ticker", async () => {
    const asked: (string | null)[] = [];
    server.use(
      http.get(`${V1}/companies`, ({ request }) => {
        const q = new URL(request.url).searchParams.get("q");
        asked.push(q);
        return HttpResponse.json({ companies: q ? [ril] : [ril, tcs] });
      }),
      http.get(`${V1}/reports/awaiting-confirmation`, () => HttpResponse.json({ reports: [] })),
      noWorkspaces,
    );
    renderWithQuery(<CompaniesPage />);
    expect(await screen.findByRole("link", { name: tcs.name })).toHaveAttribute("href", "/companies/c-tcs");
    await userEvent.type(screen.getByLabelText("Find a Company"), "RIL");
    await waitFor(() => expect(asked).toContain("RIL"));
    await waitFor(() => expect(screen.queryByRole("link", { name: tcs.name })).toBeNull());
    expect(screen.getByRole("link", { name: ril.name })).toBeInTheDocument();
  });

  it("narrows to a Workspace chosen in the navigation", async () => {
    server.use(
      http.get(`${V1}/companies`, () => HttpResponse.json({ companies: [ril, tcs] })),
      http.get(`${V1}/workspaces/w1`, () => HttpResponse.json({ id: "w1", name: "IT services", companies: [tcs] })),
      http.get(`${V1}/reports/awaiting-confirmation`, () => HttpResponse.json({ reports: [] })),
      noWorkspaces,
    );
    setSearchParams("workspace=w1");
    renderWithQuery(<CompaniesPage />);
    expect(await screen.findByText("Workspace · IT services")).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole("link", { name: ril.name })).toBeNull());
    expect(screen.getByRole("link", { name: tcs.name })).toBeInTheDocument();
  });

  it("flags Reports awaiting the Invitee's confirmation", async () => {
    server.use(
      http.get(`${V1}/companies`, () => HttpResponse.json({ companies: [ril] })),
      http.get(`${V1}/reports/awaiting-confirmation`, () => HttpResponse.json({ reports: [
        { doc_id: "d1", doc_key: "ril-ar.pdf", version: 1, filename: "ril-ar.pdf", fiscal_year: null, fiscal_year_confidence: "none",
          fiscal_year_reason: "No year is printed.", fiscal_year_method: null, period_start: null, period_end: null, report_type: null,
          company_id: "c-ril", link_status: "awaiting_confirmation", link_method: null, link_reason: "Two CINs are printed.",
          candidates: null, last_change: null, bases_present: [], processing_status: "ready", page_count: 300 },
      ] })),
      noWorkspaces,
    );
    renderWithQuery(<CompaniesPage />);
    const flag = await screen.findByRole("region", { name: "Awaiting confirmation" });
    expect(within(flag).getByRole("link", { name: "ril-ar.pdf" })).toHaveAttribute("href", "/companies/c-ril?confirm=d1");
    expect(flag).toHaveTextContent("Two CINs are printed.");
  });

  it("shows each Company's sector, filings, latest year and last activity, sortable", async () => {
    server.use(
      http.get(`${V1}/companies`, () => HttpResponse.json({ companies: [ril, tcs] })),
      http.get(`${V1}/reports/awaiting-confirmation`, () => HttpResponse.json({ reports: [] })),
      noWorkspaces,
    );
    renderWithQuery(<CompaniesPage />);
    const row = (await screen.findByRole("link", { name: ril.name })).closest("tr")!;
    expect(row).toHaveTextContent("Oil & gas");
    expect(row).toHaveTextContent("3");
    expect(row).toHaveTextContent("FY2024-25");
    expect(row).toHaveTextContent("20 Nov 2026");

    const names = () => screen.getAllByRole("link").map((a) => a.textContent);
    await userEvent.click(screen.getByRole("button", { name: /Latest year/ }));
    await userEvent.click(screen.getByRole("button", { name: /Latest year/ }));
    expect(names()).toEqual([tcs.name, ril.name]);
    await userEvent.click(screen.getByRole("button", { name: /Filings/ }));
    await userEvent.click(screen.getByRole("button", { name: /Filings/ }));
    expect(names()).toEqual([ril.name, tcs.name]);
  });

  it("filters by a Workspace chosen on the page", async () => {
    server.use(
      http.get(`${V1}/companies`, () => HttpResponse.json({ companies: [ril, tcs] })),
      http.get(`${V1}/reports/awaiting-confirmation`, () => HttpResponse.json({ reports: [] })),
      http.get(`${V1}/workspaces`, () =>
        HttpResponse.json({ workspaces: [{ id: "w1", name: "IT services", company_count: 1 }] }),
      ),
      http.get(`${V1}/workspaces/w1`, () => HttpResponse.json({ id: "w1", name: "IT services", companies: [tcs] })),
    );
    renderWithQuery(<CompaniesPage />);
    await userEvent.selectOptions(await screen.findByLabelText("Workspace"), "w1");
    expect(router.push).toHaveBeenCalledWith("/companies?workspace=w1");
  });
});
