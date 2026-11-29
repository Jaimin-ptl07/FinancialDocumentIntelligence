import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";

import { V1, renderWithQuery } from "@/test/render";
import { server, setSearchParams } from "@/test/setup";
import { CompanyReports } from "./CompanyReports";

const report = (over: Record<string, unknown>) => ({
  doc_id: "d26", doc_key: "acme-2026.pdf", version: 1, filename: "acme-2026.pdf", fiscal_year: "FY2025-26",
  fiscal_year_confidence: "high", fiscal_year_reason: null, fiscal_year_method: null, period_start: null, period_end: null,
  report_type: "annual_report", company_id: "c1", link_status: "linked", link_method: null, link_reason: null,
  candidates: null, last_change: null, bases_present: ["consolidated", "standalone"], processing_status: "ready",
  page_count: 312, ...over,
});

const schema = { id: "s-std", name: "FDI standard", description: "", is_standard: true, owned_by_me: false, owner_user_id: null,
  latest_version: 3, field_count: 2, created_at: "", updated_at: "" };

describe("CompanyReports", () => {
  it("lists each Report with its year, bases, status, pages and extraction status", async () => {
    server.use(
      http.get(`${V1}/companies/c1/reports`, () => HttpResponse.json({ reports: [report({})] })),
      http.get(`${V1}/extraction-schemas`, () => HttpResponse.json({ schemas: [schema] })),
      http.get(`${V1}/reports/d26/extracted-values`, () => HttpResponse.json({ schema_id: "s-std", version: 3, columns: [], rows: [
        { doc_id: "d26", doc_key: null, fiscal_year: "FY2025-26", company_id: "c1", values: [
          { field_id: "a", status: "extracted", value: 1, value_as_read: 1, confidence: 0.9, basis: null, read_id: "r", provenance: {}, problems: [], review: null, derived_from: [], missing_inputs: [], error: null, read_at: null, stale: false },
          { field_id: "b", status: "needs_review", value: 2, value_as_read: 2, confidence: 0.3, basis: null, read_id: "r2", provenance: {}, problems: [], review: null, derived_from: [], missing_inputs: [], error: null, read_at: null, stale: false },
        ] },
      ] })),
    );
    renderWithQuery(<CompanyReports companyId="c1" />);
    const row = (await screen.findByRole("link", { name: "acme-2026.pdf" })).closest("tr")!;
    expect(row).toHaveTextContent("FY2025-26");
    expect(row).toHaveTextContent("consolidated, standalone");
    expect(row).toHaveTextContent("Ready");
    expect(row).toHaveTextContent("312");
    await waitFor(() => expect(row).toHaveTextContent("2 of 2 Fields read · 1 to review"));
  });

  it("confirms an awaiting Report's Company and Fiscal year", async () => {
    const puts: [string, unknown][] = [];
    server.use(
      http.get(`${V1}/companies/c1/reports`, () => HttpResponse.json({ reports: [report({ link_status: "awaiting_confirmation", fiscal_year: null, fiscal_year_confidence: "none" })] })),
      http.get(`${V1}/extraction-schemas`, () => HttpResponse.json({ schemas: [] })),
      http.put(`${V1}/reports/d26/company`, async ({ request }) => {
        puts.push(["company", await request.json()]);
        return HttpResponse.json(report({}));
      }),
      http.put(`${V1}/reports/d26/fiscal-year`, async ({ request }) => {
        puts.push(["fiscal_year", await request.json()]);
        return HttpResponse.json(report({}));
      }),
    );
    setSearchParams("confirm=d26");
    renderWithQuery(<CompanyReports companyId="c1" />);
    const form = await screen.findByRole("form", { name: "Confirm acme-2026.pdf" });
    await userEvent.type(within(form).getByLabelText("Fiscal year"), "FY2025-26");
    await userEvent.click(within(form).getByRole("button", { name: "Confirm" }));
    await waitFor(() =>
      expect(puts).toEqual([
        ["company", { company_id: "c1" }],
        ["fiscal_year", { fiscal_year: "FY2025-26" }],
      ]),
    );
  });
});
