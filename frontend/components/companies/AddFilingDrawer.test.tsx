import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { useState } from "react";
import { describe, expect, it } from "vitest";

import { companyReport, processingIn } from "@/test/fixtures";
import type { CompanyReport } from "@/lib/api/schema";
import { V1, renderWithQuery } from "@/test/render";
import { server } from "@/test/setup";
import { AddFilingDrawer, useFilingUploads } from "./AddFilingDrawer";

const pdf = (name: string) => new File(["%PDF-1.7"], name, { type: "application/pdf" });

/** The Company's Reports as one request brings them; counts how often it is asked. */
function listed(reports: () => CompanyReport[]) {
  const asked = { times: 0 };
  server.use(
    http.get(`${V1}/companies/c1/reports`, () => {
      asked.times += 1;
      return HttpResponse.json({ reports: reports() });
    }),
  );
  return asked;
}

/** The drawer as the Company page holds it: the uploads outlive it. */
function Harness() {
  const uploads = useFilingUploads("c1");
  const [open, setOpen] = useState(true);
  return (
    <>
      <button type="button" onClick={() => setOpen(true)}>
        Reopen
      </button>
      <AddFilingDrawer open={open} onClose={() => setOpen(false)} uploads={uploads} />
    </>
  );
}

describe("AddFilingDrawer", () => {
  it("uploads several years at once, each with its own Fiscal year and type, and follows each one's reading", async () => {
    const sent: { name: string; fy: unknown; type: unknown }[] = [];
    server.use(
      http.post(`${V1}/companies/c1/reports`, async ({ request }) => {
        const form = await request.formData();
        const file = form.get("file") as File;
        sent.push({ name: file.name, fy: form.get("fiscal_year"), type: form.get("report_type") });
        const docId = `doc-${file.name}`;
        return HttpResponse.json(
          { report: companyReport({ doc_id: docId, filename: file.name }), created: true, ingestion_started: true },
          { status: 201 },
        );
      }),
    );
    // No request per Report: one for `/reports/{id}/processing` would fail the test.
    const asked = listed(() =>
      sent.map(({ name }) =>
        companyReport({
          doc_id: `doc-${name}`, filename: name,
          processing: processingIn(name === "ar-2023-24.pdf" ? "stopped" : "processing"),
        }),
      ),
    );
    renderWithQuery(<Harness />);
    const drawer = screen.getByRole("dialog", { name: "Add filing" });

    await userEvent.upload(within(drawer).getByLabelText("Annual report PDFs"), [
      pdf("ar-2024-25.pdf"),
      pdf("ar-2023-24.pdf"),
      pdf("annual-report.pdf"),
    ]);
    expect(within(drawer).getByLabelText("Fiscal year of ar-2024-25.pdf")).toHaveValue("FY2024-25");
    expect(within(drawer).getByLabelText("Fiscal year of ar-2023-24.pdf")).toHaveValue("FY2023-24");
    const unnamed = within(drawer).getByLabelText("Fiscal year of annual-report.pdf");
    expect(unnamed).toHaveValue("");
    await userEvent.type(unnamed, "2022-23");

    await userEvent.click(within(drawer).getByRole("button", { name: "Upload 3 filings" }));

    await waitFor(() => expect(sent).toHaveLength(3));
    expect(sent).toEqual(
      expect.arrayContaining([
        { name: "ar-2024-25.pdf", fy: "FY2024-25", type: "annual_report" },
        { name: "ar-2023-24.pdf", fy: "FY2023-24", type: "annual_report" },
        { name: "annual-report.pdf", fy: "FY2022-23", type: "annual_report" },
      ]),
    );
    const progress = within(drawer).getByRole("region", { name: "Uploads" });
    expect(await within(progress).findByText("This PDF could not be read. Upload another copy")).toBeInTheDocument();
    expect(within(progress).getByRole("button", { name: "Retry ar-2023-24.pdf" })).toBeInTheDocument();
    expect(within(progress).getAllByText("Reading sections: 412 of 1,040")).toHaveLength(2);
    expect(asked.times).toBeLessThanOrEqual(4);
  });

  it("keeps following the uploads after the drawer is closed and reopened", async () => {
    server.use(
      http.post(`${V1}/companies/c1/reports`, () =>
        HttpResponse.json({ report: companyReport({ doc_id: "doc-1" }), created: true, ingestion_started: true }, { status: 201 }),
      ),
    );
    listed(() => [companyReport({ doc_id: "doc-1", processing: processingIn("processing") })]);
    renderWithQuery(<Harness />);
    await userEvent.upload(screen.getByLabelText("Annual report PDFs"), pdf("ar-2024-25.pdf"));
    await userEvent.click(screen.getByRole("button", { name: "Upload filing" }));
    expect(await screen.findByText("Reading sections: 412 of 1,040")).toBeInTheDocument();

    await userEvent.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Add filing" })).toBeNull());
    await userEvent.click(screen.getByRole("button", { name: "Reopen" }));
    const progress = within(screen.getByRole("region", { name: "Uploads" }));
    expect(progress.getByText("ar-2024-25.pdf")).toBeInTheDocument();
  });

  it("asks for a Report by itself once it is filed under another Company", async () => {
    server.use(
      http.post(`${V1}/companies/c1/reports`, () =>
        HttpResponse.json({ report: companyReport({ doc_id: "doc-1" }), created: true, ingestion_started: true }, { status: 201 }),
      ),
      http.get(`${V1}/reports/doc-1/processing`, () => HttpResponse.json(processingIn("finished"))),
    );
    listed(() => []);
    renderWithQuery(<Harness />);
    await userEvent.upload(screen.getByLabelText("Annual report PDFs"), pdf("ar-2024-25.pdf"));
    await userEvent.click(screen.getByRole("button", { name: "Upload filing" }));
    expect(await screen.findByText("Figures ready")).toBeInTheDocument();
  });

  it("does not ask for each Report when the list fails", async () => {
    server.use(
      http.post(`${V1}/companies/c1/reports`, () =>
        HttpResponse.json({ report: companyReport({ doc_id: "doc-1" }), created: true, ingestion_started: true }, { status: 201 }),
      ),
      http.get(`${V1}/companies/c1/reports`, () => HttpResponse.json({ detail: "down" }, { status: 503 })),
    );
    let single = 0;
    server.use(http.get(`${V1}/reports/doc-1/processing`, () => ((single += 1), HttpResponse.json(processingIn("finished")))));
    renderWithQuery(<Harness />);
    await userEvent.upload(screen.getByLabelText("Annual report PDFs"), pdf("ar-2024-25.pdf"));
    await userEvent.click(screen.getByRole("button", { name: "Upload filing" }));
    expect(await screen.findByText("The status did not load")).toBeInTheDocument();
    expect(single).toBe(0);
  });

  it("refuses a Fiscal year it cannot read, and says why an upload failed", async () => {
    server.use(
      http.post(`${V1}/companies/c1/reports`, () =>
        HttpResponse.json({ detail: "this file is already Report d1, filed under another Company" }, { status: 409 }),
      ),
    );
    renderWithQuery(<Harness />);
    await userEvent.upload(screen.getByLabelText("Annual report PDFs"), pdf("report.pdf"));
    await userEvent.type(screen.getByLabelText("Fiscal year of report.pdf"), "last year");
    await userEvent.click(screen.getByRole("button", { name: "Upload filing" }));
    expect(screen.getByText("Write it as FY2024-25")).toBeInTheDocument();

    await userEvent.clear(screen.getByLabelText("Fiscal year of report.pdf"));
    await userEvent.click(screen.getByRole("button", { name: "Upload filing" }));
    expect(await screen.findByText(/filed under another Company/)).toBeInTheDocument();
  });

  it("says which Report already covers the year, and replaces it only when asked (#183)", async () => {
    const sent: FormDataEntryValue[][] = [];
    server.use(
      http.post(`${V1}/companies/c1/reports`, async ({ request }) => {
        const form = await request.formData();
        const file = form.get("file") as File;
        const replaces = form.get("replaces");
        sent.push([file.name, form.get("fiscal_year")!, replaces ?? "none"]);
        if (file.name === "ar-2024-25.pdf" && !replaces) {
          return HttpResponse.json(
            {
              detail: "Acme already has a Report for FY2024-25: first.pdf.",
              existing_report: {
                doc_id: "d1", filename: "first.pdf", fiscal_year: "FY2024-25", version: 1,
                uploaded_at: "2026-11-29T10:00:00Z",
              },
            },
            { status: 409 },
          );
        }
        return HttpResponse.json(
          { report: companyReport({ doc_id: `doc-${file.name}` }), created: true, ingestion_started: true },
          { status: 201 },
        );
      }),
    );
    listed(() => [
      companyReport({ doc_id: "doc-ar-2023-24.pdf", processing: processingIn("processing") }),
      companyReport({ doc_id: "doc-ar-2024-25.pdf", processing: processingIn("waiting") }),
    ]);
    renderWithQuery(<Harness />);
    await userEvent.upload(screen.getByLabelText("Annual report PDFs"), [pdf("ar-2024-25.pdf"), pdf("ar-2023-24.pdf")]);
    await userEvent.click(screen.getByRole("button", { name: "Upload 2 filings" }));

    // The other year goes through; this one says why it did not.
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Not uploaded yet");
    expect(alert).toHaveTextContent("FY2024-25 already has a report here: first.pdf");
    expect(await screen.findByText("Reading sections: 412 of 1,040")).toBeInTheDocument();
    expect(sent).toHaveLength(2);

    await userEvent.click(within(alert).getByRole("button", { name: "Replace first.pdf with ar-2024-25.pdf" }));
    await waitFor(() => expect(sent.at(-1)).toEqual(["ar-2024-25.pdf", "FY2024-25", "d1"]));
    await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
    const uploads = within(screen.getByRole("region", { name: "Uploads" }));
    expect(uploads.getAllByRole("listitem", { name: "ar-2024-25.pdf" })).toHaveLength(1);
  });

  it("cannot upload before a file is chosen", () => {
    renderWithQuery(<Harness />);
    expect(screen.getByRole("button", { name: "Upload filing" })).toBeDisabled();
  });
});
