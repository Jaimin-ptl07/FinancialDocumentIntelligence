import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { useState } from "react";
import { describe, expect, it } from "vitest";

import { companyReport } from "@/test/fixtures";
import { STAGES } from "@/lib/stages";
import { V1, renderWithQuery } from "@/test/render";
import { server } from "@/test/setup";
import { AddFilingDrawer, useFilingUploads } from "./AddFilingDrawer";

const API = "http://localhost:8000";
const pdf = (name: string) => new File(["%PDF-1.7"], name, { type: "application/pdf" });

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
      http.get(`${API}/documents/:docId/stages`, ({ params }) =>
        HttpResponse.json({
          stages:
            params.docId === "doc-ar-2023-24.pdf"
              ? [{ name: "ocr", status: "failed", error: "Azure returned 429" }]
              : [{ name: "ocr", status: "done", error: null }, { name: "normalize", status: "running", error: null }],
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
    expect(await within(progress).findByText("Stopped at ocr")).toBeInTheDocument();
    expect(within(progress).getByText("Azure returned 429")).toBeInTheDocument();
    expect((await within(progress).findAllByText(`1/${STAGES.length} stages`)).length).toBe(2);
  });

  it("keeps following the uploads after the drawer is closed and reopened", async () => {
    server.use(
      http.post(`${V1}/companies/c1/reports`, () =>
        HttpResponse.json({ report: companyReport({ doc_id: "doc-1" }), created: true, ingestion_started: true }, { status: 201 }),
      ),
      http.get(`${API}/documents/doc-1/stages`, () =>
        HttpResponse.json({ stages: [{ name: "ocr", status: "running", error: null }] }),
      ),
    );
    renderWithQuery(<Harness />);
    await userEvent.upload(screen.getByLabelText("Annual report PDFs"), pdf("ar-2024-25.pdf"));
    await userEvent.click(screen.getByRole("button", { name: "Upload filing" }));
    expect(await screen.findByText(`0/${STAGES.length} stages`)).toBeInTheDocument();

    await userEvent.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Add filing" })).toBeNull());
    await userEvent.click(screen.getByRole("button", { name: "Reopen" }));
    const progress = within(screen.getByRole("region", { name: "Uploads" }));
    expect(progress.getByText("ar-2024-25.pdf")).toBeInTheDocument();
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

  it("cannot upload before a file is chosen", () => {
    renderWithQuery(<Harness />);
    expect(screen.getByRole("button", { name: "Upload filing" })).toBeDisabled();
  });
});
