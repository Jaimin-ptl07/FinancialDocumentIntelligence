import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";

import { V1, renderWithQuery } from "@/test/render";
import { server, setSearchParams } from "@/test/setup";
import CompaniesPage from "./page";

const ril = { id: "c-ril", cin: "L17110MH1973PLC019786", name: "Reliance Industries Limited" };
const tcs = { id: "c-tcs", cin: "L22210MH1995PLC084781", name: "Tata Consultancy Services Limited" };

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
    );
    renderWithQuery(<CompaniesPage />);
    const flag = await screen.findByRole("region", { name: "Awaiting confirmation" });
    expect(within(flag).getByRole("link", { name: "ril-ar.pdf" })).toHaveAttribute("href", "/companies/c-ril/reports?confirm=d1");
    expect(flag).toHaveTextContent("Two CINs are printed.");
  });
});
