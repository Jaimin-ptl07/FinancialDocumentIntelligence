import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";

import { companyReport } from "@/test/fixtures";
import { V1, renderWithQuery } from "@/test/render";
import { server, setSearchParams } from "@/test/setup";
import { CompanyFilings } from "./CompanyFilings";

const reports = (list: ReturnType<typeof companyReport>[]) =>
  http.get(`${V1}/companies/c1/reports`, () => HttpResponse.json({ reports: list }));

describe("CompanyFilings", () => {
  it("groups the Company's Reports by Fiscal year, newest first, with what each row says", async () => {
    server.use(
      reports([
        companyReport({ doc_id: "d26", filename: "acme-2026.pdf", version: 2 }),
        companyReport({
          doc_id: "d25", filename: "acme-2025.pdf", fiscal_year: "FY2024-25", processing_status: "processing",
          stages_done: 6, stages_total: 15, bases_present: [], page_count: null,
        }),
        companyReport({ doc_id: "dx", filename: "unknown.pdf", fiscal_year: null, processing_status: "failed", failed_stage: "ocr" }),
      ]),
    );
    renderWithQuery(<CompanyFilings companyId="c1" />);

    const years = await screen.findAllByRole("heading", { level: 3 });
    expect(years.map((h) => h.textContent)).toEqual(["FY2025-26", "FY2024-25", "Fiscal year not known yet"]);

    const newest = within(screen.getByRole("region", { name: "FY2025-26" }));
    const row = newest.getByRole("link", { name: "acme-2026.pdf" }).closest("tr")!;
    expect(row).toHaveTextContent("v2");
    expect(row).toHaveTextContent("Annual report");
    expect(row).toHaveTextContent("consolidated, standalone");
    expect(row).toHaveTextContent("Ready");
    expect(row).toHaveTextContent("312");
    expect(newest.getByRole("link", { name: "acme-2026.pdf" })).toHaveAttribute("href", "/companies/c1/reports/d26");

    expect(screen.getByRole("region", { name: "FY2024-25" })).toHaveTextContent("Reading · 6/15");
    expect(screen.getByRole("region", { name: "Fiscal year not known yet" })).toHaveTextContent("Failed at ocr");
  });

  it("raises the awaiting-confirmation banner and confirms the Report through the S2.3 flow", async () => {
    const puts: unknown[] = [];
    server.use(
      reports([
        companyReport({
          link_status: "awaiting_confirmation", link_method: "asserted_by_invitee",
          link_reason: "uploaded into Acme (L1…), but the Report prints the CIN U2… of Other Limited",
          candidates: {
            cins: [{ cin: "U72200KA2000PTC012345", name: "Other Limited", page: 1 }],
            names: [],
            companies: [
              { id: "c1", cin: "L17110MH1973PLC019786", name: "Acme" },
              { id: "c2", cin: "U72200KA2000PTC012345", name: "Other Limited" },
            ],
          },
        }),
      ]),
      http.put(`${V1}/reports/d26/company`, async ({ request }) => {
        puts.push(await request.json());
        return HttpResponse.json(companyReport({ company_id: "c2" }));
      }),
    );
    renderWithQuery(<CompanyFilings companyId="c1" />);

    const banner = await screen.findByRole("region", { name: "Awaiting confirmation" });
    expect(banner).toHaveTextContent("Other Limited");
    expect(banner).toHaveTextContent("Nothing is moved until you confirm");
    await userEvent.click(within(banner).getByRole("button", { name: "Review" }));

    const form = await screen.findByRole("form", { name: "Confirm acme-2026.pdf" });
    await userEvent.selectOptions(within(form).getByLabelText("Company"), "c2");
    await userEvent.click(within(form).getByRole("button", { name: "Confirm" }));
    await waitFor(() => expect(puts).toEqual([{ company_id: "c2" }]));
  });

  it("opens the confirmation a link points at", async () => {
    server.use(reports([companyReport({ link_status: "awaiting_confirmation" })]));
    setSearchParams("confirm=d26");
    renderWithQuery(<CompanyFilings companyId="c1" />);
    expect(await screen.findByRole("form", { name: "Confirm acme-2026.pdf" })).toBeInTheDocument();
  });

  it("deletes a filing from its actions menu once confirmed", async () => {
    let list = [companyReport({})];
    const deleted: string[] = [];
    server.use(
      http.get(`${V1}/companies/c1/reports`, () => HttpResponse.json({ reports: list })),
      http.delete(`${V1}/companies/c1/reports/d26`, () => {
        deleted.push("d26");
        list = [];
        return new HttpResponse(null, { status: 204 });
      }),
    );
    renderWithQuery(<CompanyFilings companyId="c1" />);

    await userEvent.click(await screen.findByRole("button", { name: "Actions for acme-2026.pdf" }));
    const menu = screen.getByRole("menu", { name: "Actions for acme-2026.pdf" });
    expect(within(menu).getByRole("menuitem", { name: "Open viewer" })).toHaveAttribute("href", "/companies/c1/reports/d26");
    await userEvent.click(within(menu).getByRole("menuitem", { name: "Delete" }));

    const dialog = screen.getByRole("dialog", { name: "Delete this filing?" });
    expect(deleted).toEqual([]);
    await userEvent.click(within(dialog).getByRole("button", { name: "Delete filing" }));
    await waitFor(() => expect(deleted).toEqual(["d26"]));
    expect(await screen.findByText("No annual reports yet")).toBeInTheDocument();
  });

  it("re-uploads a Report as its next version from the actions menu", async () => {
    let form: FormData | null = null;
    server.use(
      reports([companyReport({})]),
      http.post(`${V1}/companies/c1/reports`, async ({ request }) => {
        form = await request.formData();
        return HttpResponse.json(
          { report: companyReport({ doc_id: "d27", version: 2 }), created: true, ingestion_started: true },
          { status: 201 },
        );
      }),
      http.get("http://localhost:8000/documents/d27/stages", () =>
        HttpResponse.json({ stages: [{ name: "ocr", status: "running", error: null }] }),
      ),
    );
    renderWithQuery(<CompanyFilings companyId="c1" />);

    await userEvent.click(await screen.findByRole("button", { name: "Actions for acme-2026.pdf" }));
    await userEvent.click(screen.getByRole("menuitem", { name: "Re-upload as new version" }));
    const drawer = screen.getByRole("dialog", { name: "Upload a new version" });
    await userEvent.upload(
      within(drawer).getByLabelText("Annual report PDFs"),
      new File(["%PDF"], "acme-2026-corrected.pdf", { type: "application/pdf" }),
    );
    expect(within(drawer).getByLabelText("Fiscal year of acme-2026-corrected.pdf")).toHaveValue("FY2025-26");
    await userEvent.click(within(drawer).getByRole("button", { name: "Upload new version" }));

    await waitFor(() => expect(form?.get("replaces")).toBe("d26"));
    expect(form!.get("fiscal_year")).toBe("FY2025-26");
    expect(form!.get("report_type")).toBe("annual_report");
  });
});
