import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";

import { companyReport, processingIn } from "@/test/fixtures";
import { V1, renderWithQuery } from "@/test/render";
import { router, server, setPathname, setSearchParams } from "@/test/setup";
import { CompanyFilings } from "./CompanyFilings";
import { FilingUploadsProvider } from "./FilingUploads";

const reports = (list: ReturnType<typeof companyReport>[]) =>
  http.get(`${V1}/companies/c1/reports`, () => HttpResponse.json({ reports: list }));

/** The Reports tab as the Company frame holds it: the upload drawer lives above the tabs. */
const mount = () =>
  renderWithQuery(
    <FilingUploadsProvider companyId="c1">
      <CompanyFilings companyId="c1" />
    </FilingUploadsProvider>,
  );

describe("CompanyFilings (the Reports tab)", () => {
  it("groups the Company's Reports by Fiscal year, newest first, with what each row says", async () => {
    server.use(
      reports([
        companyReport({ doc_id: "d26", filename: "acme-2026.pdf", version: 2 }),
        companyReport({
          doc_id: "d25", filename: "acme-2025.pdf", fiscal_year: "FY2024-25", processing: processingIn("processing"), bases_present: [], page_count: null,
        }),
        companyReport({ doc_id: "dx", filename: "unknown.pdf", fiscal_year: null, processing: processingIn("stopped") }),
      ]),
    );
    mount();

    const years = await screen.findAllByRole("heading", { level: 3 });
    expect(years.map((h) => h.textContent)).toEqual(["FY2025-26", "FY2024-25", "Fiscal year not known yet"]);

    const newest = within(screen.getByRole("region", { name: "FY2025-26" }));
    const row = newest.getByRole("link", { name: "acme-2026.pdf" }).closest("tr")!;
    expect(row).toHaveTextContent("v2");
    expect(row).toHaveTextContent("Annual report");
    expect(row).toHaveTextContent("Consolidated, Standalone");
    expect(row).toHaveTextContent("Search readyFigures ready");
    expect(row).toHaveTextContent("312");
    expect(newest.getByRole("link", { name: "acme-2026.pdf" })).toHaveAttribute("href", "/companies/c1/reports/d26");
    expect(newest.getByRole("link", { name: "Open acme-2026.pdf in the viewer" })).toHaveAttribute(
      "href",
      "/companies/c1/reports/d26",
    );

    // Each Report says what happens to it; its steps done are also a progress bar.
    const reading = screen.getByRole("region", { name: "FY2024-25" });
    expect(reading).toHaveTextContent("Reading sections: 412 of 1,040");
    expect(within(reading).getByRole("progressbar", { name: "Steps done for acme-2025.pdf" })).toHaveAttribute(
      "aria-valuenow",
      "1",
    );
    expect(screen.getByRole("region", { name: "Fiscal year not known yet" })).toHaveTextContent(
      "This PDF could not be read. Upload another copy",
    );
  });

  it("shows what a Retry brought at once, then reads the list again", async () => {
    let list = [companyReport({ processing: processingIn("stopped", { retry_cost_inr: 0 }) })];
    let hold: Promise<void> | null = null;
    server.use(
      http.get(`${V1}/companies/c1/reports`, async () => {
        await hold;
        return HttpResponse.json({ reports: list });
      }),
      http.post(`${V1}/reports/d26/processing/retry`, () =>
        HttpResponse.json(processingIn("waiting"), { status: 202 }),
      ),
    );
    mount();
    const retry = await screen.findByRole("button", { name: "Retry acme-2026.pdf" });
    let go = () => undefined as void;
    hold = new Promise((resolve) => (go = resolve));
    list = [companyReport({ processing: processingIn("processing") })];
    await userEvent.click(retry);
    expect(await screen.findByText("Waiting to start. 3 Reports ahead")).toBeInTheDocument();
    go();
    expect(await screen.findByText("Reading sections: 412 of 1,040")).toBeInTheDocument();
  });

  it("raises the awaiting-confirmation notice and confirms the Report through the S2.3 flow", async () => {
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
    mount();

    const banner = await screen.findByRole("region", { name: "Awaiting confirmation" });
    expect(banner).toHaveTextContent("One report is awaiting your confirmation");
    expect(banner).toHaveTextContent("Other Limited");
    expect(banner).toHaveTextContent("Nothing is moved until you confirm");
    await userEvent.click(within(banner).getByRole("button", { name: "Review" }));

    const form = await screen.findByRole("form", { name: "Confirm acme-2026.pdf" });
    await userEvent.selectOptions(within(form).getByLabelText("Company"), "c2");
    await userEvent.click(within(form).getByRole("button", { name: "Confirm" }));
    await waitFor(() => expect(puts).toEqual([{ company_id: "c2" }]));
  });

  const existing = {
    doc_id: "d1", filename: "first.pdf", fiscal_year: "FY2025-26", version: 1, uploaded_at: "2026-11-01T10:00:00Z",
  };
  const clashing = companyReport({
    link_status: "awaiting_confirmation",
    link_reason: "Acme already has a Report for FY2025-26: first.pdf. It stays in use until you confirm",
    existing_report: existing,
  });

  it("replaces the Report that already covers the year only by a button that says so (#183)", async () => {
    const puts: unknown[] = [];
    server.use(
      reports([clashing, companyReport({ doc_id: "d1", filename: "first.pdf" })]),
      http.put(`${V1}/reports/d26/company`, async ({ request }) => {
        puts.push(await request.json());
        return HttpResponse.json(companyReport({}));
      }),
      http.put(`${V1}/reports/d26/fiscal-year`, () => HttpResponse.json(companyReport({}))),
    );
    mount();
    const banner = await screen.findByRole("region", { name: "Awaiting confirmation" });
    expect(banner).toHaveTextContent("already has a Report for FY2025-26: first.pdf");
    await userEvent.click(within(banner).getByRole("button", { name: "Review" }));

    const form = await screen.findByRole("form", { name: "Confirm acme-2026.pdf" });
    expect(within(form).getByRole("status")).toHaveTextContent("FY2025-26 already has a report there: first.pdf");
    expect(within(form).queryByRole("button", { name: "Confirm" })).toBeNull();
    await userEvent.click(within(form).getByRole("button", { name: "Replace the existing report" }));
    await waitFor(() => expect(puts).toEqual([{ company_id: "c1", replaces: "d1" }]));
    await waitFor(() => expect(screen.queryByRole("form", { name: "Confirm acme-2026.pdf" })).toBeNull());
  });

  it("corrects the year of a Report whose year was taken, and asks again if the new one is too (#183)", async () => {
    const calls: unknown[] = [];
    server.use(
      reports([clashing]),
      http.put(`${V1}/reports/d26/fiscal-year`, async ({ request }) => {
        const body = (await request.json()) as { fiscal_year: string };
        calls.push(body);
        return HttpResponse.json(
          companyReport({
            fiscal_year: body.fiscal_year, fiscal_year_method: "confirmed_by_invitee",
            link_status: body.fiscal_year === "FY2024-25" ? "awaiting_confirmation" : "linked",
          }),
        );
      }),
      http.put(`${V1}/reports/d26/company`, async ({ request }) => {
        calls.push(await request.json());
        return HttpResponse.json(
          { detail: "taken", existing_report: { ...existing, doc_id: "d9", filename: "other.pdf", fiscal_year: "FY2024-25" } },
          { status: 409 },
        );
      }),
    );
    mount();
    await userEvent.click(await screen.findByRole("button", { name: "Review", expanded: false }));
    const form = await screen.findByRole("form", { name: "Confirm acme-2026.pdf" });
    const year = within(form).getByLabelText("Fiscal year");
    await userEvent.clear(year);
    await userEvent.type(year, "FY2024-25");
    await userEvent.click(within(form).getByRole("button", { name: "Confirm" }));
    expect(await within(form).findByText("other.pdf")).toBeInTheDocument();
    expect(within(form).getByRole("button", { name: "Replace the existing report" })).toBeInTheDocument();
    expect(calls).toEqual([{ fiscal_year: "FY2024-25" }, { company_id: "c1" }]);

    await userEvent.clear(year);
    await userEvent.type(year, "FY2023-24");
    await userEvent.click(within(form).getByRole("button", { name: "Confirm" }));
    await waitFor(() => expect(calls).toHaveLength(3));
    expect(calls.at(-1)).toEqual({ fiscal_year: "FY2023-24" });
    await waitFor(() => expect(screen.queryByRole("form", { name: "Confirm acme-2026.pdf" })).toBeNull());
  });

  it("opens the confirmation a link points at, and drops the request from the address once it closes", async () => {
    server.use(reports([companyReport({ link_status: "awaiting_confirmation" })]));
    setPathname("/companies/c1/reports");
    setSearchParams("confirm=d26");
    mount();
    const form = await screen.findByRole("form", { name: "Confirm acme-2026.pdf" });
    await userEvent.click(within(form).getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("form", { name: "Confirm acme-2026.pdf" })).toBeNull();
    expect(router.replace).toHaveBeenCalledWith("/companies/c1/reports");
  });

  it("deletes a Report from its actions menu once confirmed", async () => {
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
    mount();

    await userEvent.click(await screen.findByRole("button", { name: "Actions for acme-2026.pdf" }));
    await userEvent.click(within(screen.getByRole("menu")).getByRole("menuitem", { name: "Delete" }));

    const dialog = screen.getByRole("dialog", { name: "Delete this report?" });
    expect(deleted).toEqual([]);
    await userEvent.click(within(dialog).getByRole("button", { name: "Delete report" }));
    await waitFor(() => expect(deleted).toEqual(["d26"]));
    expect(await screen.findByText("No reports yet")).toBeInTheDocument();
  });

  it("invites an upload when the Company has no Reports, and opens the drawer", async () => {
    server.use(reports([]));
    mount();
    expect(await screen.findByText("No reports yet")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Upload report" }));
    expect(screen.getByRole("dialog", { name: "Add filing" })).toBeInTheDocument();
  });

  it("says what failed and retries when the Reports do not load", async () => {
    let calls = 0;
    server.use(
      http.get(`${V1}/companies/c1/reports`, () => {
        calls += 1;
        return calls === 1
          ? HttpResponse.json({ detail: "the registry is unavailable" }, { status: 503 })
          : HttpResponse.json({ reports: [companyReport({})] });
      }),
    );
    mount();
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("The reports did not load");
    expect(alert).toHaveTextContent("the registry is unavailable");
    await userEvent.click(within(alert).getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("link", { name: "acme-2026.pdf" })).toBeInTheDocument();
  });

  it("keeps its rows and an open question when a later request fails, and says so", async () => {
    server.use(reports([companyReport({ processing: processingIn("stopped") })]));
    const { client } = mount();
    await userEvent.click(await screen.findByRole("button", { name: "Retry acme-2026.pdf" }));
    server.use(http.get(`${V1}/companies/c1/reports`, () => HttpResponse.json({ detail: "down" }, { status: 503 })));
    await client.refetchQueries({ queryKey: ["company-reports", "c1"] });
    expect(await screen.findByText(/may be out of date/)).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.getByRole("button", { name: "Accept the cost and retry" })).toBeInTheDocument();
  });

  it("uploads a Report's next version from the actions menu", async () => {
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
    );
    mount();

    await userEvent.click(await screen.findByRole("button", { name: "Actions for acme-2026.pdf" }));
    await userEvent.click(screen.getByRole("menuitem", { name: "Upload a new version" }));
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
