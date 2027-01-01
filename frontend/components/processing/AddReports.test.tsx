import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";

import { batchDetail, batchReport } from "@/test/batchFixtures";
import { companyReport, companySummary } from "@/test/fixtures";
import { V1, renderWithQuery } from "@/test/render";
import { server } from "@/test/setup";
import { BatchDetail } from "./BatchDetail";

const ONE = `${V1}/batches/b1`;
const pdf = (name: string) => new File(["%PDF-1.7"], name, { type: "application/pdf" });
const held = [
  companyReport({ doc_id: "d1", filename: "acme-2026.pdf" }),
  companyReport({ doc_id: "d2", filename: "acme-2024.pdf", fiscal_year: "FY2023-24" }),
];

async function open() {
  server.use(
    http.get(ONE, () => HttpResponse.json(batchDetail([batchReport(9)]))),
    http.get(`${V1}/companies`, () => HttpResponse.json({ companies: [companySummary({ id: "c1", name: "Acme" })] })),
    http.get(`${V1}/companies/c1/reports`, () => HttpResponse.json({ reports: held })),
  );
  renderWithQuery(<BatchDetail batchId="b1" />);
  await userEvent.click(await screen.findByRole("combobox", { name: /Company/ }));
  await userEvent.click(await screen.findByRole("option", { name: /Acme/ }));
}

const uploads = () => within(screen.getByRole("list", { name: "Uploads into the Batch" }));
const choose = (...names: string[]) => userEvent.upload(screen.getByLabelText("Annual report PDFs of Acme"), names.map(pdf));

describe("adding Reports to a draft", () => {
  it("adds those FDI holds, and says why one was refused", async () => {
    await open();
    const sent: unknown[] = [];
    server.use(http.post(`${ONE}/reports`, async ({ request }) => {
      sent.push(await request.json());
      return HttpResponse.json({ added: ["d1"], refused: [{ doc_id: "d2", reason: "Nothing is missing in the Report." }] });
    }));
    await userEvent.click(await screen.findByRole("checkbox", { name: /acme-2026\.pdf/ }));
    await userEvent.click(screen.getByRole("checkbox", { name: /acme-2024\.pdf/ }));
    await userEvent.click(screen.getByRole("button", { name: "Add 2 Reports" }));
    expect(await screen.findByText("1 Report added.")).toBeInTheDocument();
    expect(screen.getByText("acme-2024.pdf: Nothing is missing in the Report.")).toBeInTheDocument();
    expect(sent).toEqual([{ doc_ids: ["d1", "d2"] }]);
    expect(screen.getByRole("checkbox", { name: /acme-2026\.pdf/ })).not.toBeChecked();
  });

  it("says why when none was added", async () => {
    await open();
    server.use(http.post(`${ONE}/reports`, () => HttpResponse.json(
      { detail: "The Report is being processed.", refused: [{ doc_id: "d1", reason: "The Report is being processed." }] },
      { status: 409 })));
    await userEvent.click(await screen.findByRole("checkbox", { name: /acme-2026\.pdf/ }));
    await userEvent.click(screen.getByRole("button", { name: "Add 1 Report" }));
    expect(await screen.findByText("No Report was added.")).toBeInTheDocument();
    expect(screen.getByText("acme-2026.pdf: The Report is being processed.")).toBeInTheDocument();
  });

  it("uploads PDFs into the Batch, four at a time, and holds Start back meanwhile", async () => {
    await open();
    const forms: FormData[] = [];
    const answer: (() => void)[] = [];
    server.use(http.post(`${V1}/companies/c1/reports`, async ({ request }) => {
      forms.push(await request.formData());
      await new Promise<void>((done) => answer.push(done));
      return HttpResponse.json({ report: companyReport(), created: true, ingestion_started: false, batch_refused: null }, { status: 201 });
    }));
    await choose(...[2016, 2018, 2020, 2022, 2024, 2026].map((y) => `acme-${y}.pdf`));
    expect(screen.getByLabelText("Fiscal year of acme-2026.pdf")).toHaveValue("FY2025-26");
    await userEvent.click(screen.getByRole("button", { name: "Upload 6 PDFs" }));
    await waitFor(() => expect(forms).toHaveLength(4));
    expect(uploads().getAllByText("Uploading")).toHaveLength(4);
    expect(uploads().getAllByText("Waiting to be uploaded")).toHaveLength(2);
    expect(screen.getByRole("button", { name: "Start" })).toBeDisabled();
    expect(screen.getByText(/6 PDFs are still being uploaded/)).toBeInTheDocument();
    answer[0]();
    await waitFor(() => expect(forms).toHaveLength(5));
    answer.slice(1).forEach((done) => done());
    await waitFor(() => expect(forms).toHaveLength(6));
    answer[5]();
    await waitFor(() => expect(uploads().getAllByText("Added")).toHaveLength(6));
    expect(forms[0].get("batch_id")).toBe("b1");
    expect(forms[0].get("fiscal_year")).toBe("FY2015-16");
    expect(screen.getByRole("button", { name: "Start" })).toBeEnabled();
  });

  it("says why an uploaded PDF is not in the Batch, or was not taken", async () => {
    await open();
    server.use(http.post(`${V1}/companies/c1/reports`, async ({ request }) => {
      const name = ((await request.formData()).get("file") as File).name;
      return name.includes("2026")
        ? HttpResponse.json({ report: companyReport(), created: false, ingestion_started: false, batch_refused: "Nothing is missing in the Report." })
        : HttpResponse.json({ detail: "file exceeds 50 MB" }, { status: 413 });
    }));
    await choose("acme-2026.pdf", "acme-2024.pdf");
    await userEvent.click(screen.getByRole("button", { name: "Upload 2 PDFs" }));
    expect(await screen.findByText("Nothing is missing in the Report.")).toBeInTheDocument();
    expect(uploads().getByText("Not added")).toBeInTheDocument();
    expect(await screen.findByText("file exceeds 50 MB")).toBeInTheDocument();
    expect(uploads().getByText("Not uploaded")).toBeInTheDocument();
  });

  it("asks before a Report of the same Fiscal year is replaced", async () => {
    await open();
    const replaced: unknown[] = [];
    server.use(http.post(`${V1}/companies/c1/reports`, async ({ request }) => {
      replaced.push((await request.formData()).get("replaces"));
      return replaced.length === 1
        ? HttpResponse.json({ detail: "taken", existing_report: { doc_id: "d1", filename: "old.pdf", fiscal_year: "FY2025-26", uploaded_at: null } }, { status: 409 })
        : HttpResponse.json({ report: companyReport(), created: true, ingestion_started: false, batch_refused: null }, { status: 201 });
    }));
    await choose("acme-2026.pdf");
    await userEvent.click(screen.getByRole("button", { name: "Upload 1 PDF" }));
    await userEvent.click(await screen.findByRole("button", { name: "Replace old.pdf with acme-2026.pdf" }));
    expect(await uploads().findByText("Added")).toBeInTheDocument();
    expect(replaced).toEqual([null, "d1"]);
  });
});
