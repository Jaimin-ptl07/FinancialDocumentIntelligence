import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { describe, expect, it, vi } from "vitest";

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
    http.get(`${V1}/companies`, () => HttpResponse.json({ companies: [companySummary({ id: "c1", name: "Acme" }), companySummary({ id: "c2", name: "Borg" })] })),
    http.get(`${V1}/companies/c1/reports`, () => HttpResponse.json({ reports: held })),
  );
  const shown = renderWithQuery(<BatchDetail batchId="b1" />);
  await userEvent.click(await screen.findByRole("combobox", { name: /Company/ }));
  await userEvent.click(await screen.findByRole("option", { name: /Acme/ }));
  return shown;
}
const added = () => HttpResponse.json({ report: companyReport(), created: true, batch_refused: null }, { status: 201 });

const uploads = () => within(screen.getByRole("list", { name: "Uploads into the Batch" }));
const choose = (...names: string[]) => userEvent.upload(screen.getByLabelText("Annual report PDFs of Acme"), names.map(pdf));

describe("adding Reports to a draft", () => {
  it("adds those FDI holds, and says why one was refused", async () => {
    await open();
    let lists = 1;
    server.use(http.get(`${V1}/companies/c1/reports`, () => { lists += 1; return HttpResponse.json({ reports: held }); }));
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
    // Its status there is another one now.
    await waitFor(() => expect(lists).toBe(2));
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

  it("says that replacing one that is in the draft too leaves both in it", async () => {
    await open();
    server.use(http.post(`${V1}/companies/c1/reports`, () => HttpResponse.json(
      { detail: "taken", existing_report: { doc_id: "d1", filename: "old.pdf", fiscal_year: "FY2025-26", uploaded_at: null, version: 1 } }, { status: 409 })));
    await choose("acme-2026.pdf");
    await userEvent.click(screen.getByRole("button", { name: "Upload 1 PDF" }));
    expect(await screen.findByText(/If it is in this Batch too, both stay in it and both are paid for. You can remove the older one below/)).toBeInTheDocument();
  });

  it("sends a PDF again whose answer was lost, and says when it was in the Batch already", async () => {
    await open();
    let n = 0;
    server.use(http.post(`${V1}/companies/c1/reports`, () => {
      n += 1;
      return n === 1 ? HttpResponse.error()
        : HttpResponse.json({ report: companyReport(), created: false, batch_refused: "The Report is in this Batch already." });
    }));
    await choose("acme-2026.pdf");
    await userEvent.click(screen.getByRole("button", { name: "Upload 1 PDF" }));
    expect(await screen.findByText(/No answer came/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Send acme-2026.pdf again" }));
    expect(await screen.findByText("The Report is in this Batch already.")).toBeInTheDocument();
    expect(uploads().getAllByRole("listitem")).toHaveLength(1);
  });

  it("does not say that no answer came when there was one", async () => {
    await open();
    server.use(http.post(`${V1}/companies/c1/reports`, () => HttpResponse.json({ detail: "away" }, { status: 503 })));
    await choose("acme-2026.pdf");
    await userEvent.click(screen.getByRole("button", { name: "Upload 1 PDF" }));
    expect(await screen.findByText(/could not be taken/)).toBeInTheDocument();
    expect(screen.queryByText(/No answer came/)).toBeNull();
  });

  it("adds the same PDF once when it was chosen twice", async () => {
    await open();
    let n = 0;
    server.use(http.post(`${V1}/companies/c1/reports`, () => {
      n += 1;
      return n === 1 ? added()
        : HttpResponse.json({ report: companyReport(), created: false, batch_refused: "The Report is in this Batch already." });
    }));
    await choose("acme-2026.pdf", "acme-2026.pdf");
    await userEvent.click(screen.getByRole("button", { name: "Upload 2 PDFs" }));
    expect(await uploads().findByText("Added")).toBeInTheDocument();
    expect(await uploads().findByText("Not added")).toBeInTheDocument();
  });

  it("drops what waits when the page is left, and says so before", async () => {
    const { unmount } = await open();
    let n = 0;
    const answer: (() => void)[] = [];
    server.use(http.post(`${V1}/companies/c1/reports`, async () => {
      n += 1;
      await new Promise<void>((done) => answer.push(done));
      return added();
    }));
    await choose(...[2016, 2018, 2020, 2022, 2024, 2026].map((y) => `acme-${y}.pdf`));
    await userEvent.click(screen.getByRole("button", { name: "Upload 6 PDFs" }));
    await waitFor(() => expect(answer).toHaveLength(4));
    expect(screen.getByText("Leaving this page drops those that still wait; those being uploaded are still added.")).toBeInTheDocument();
    unmount();
    answer.forEach((done) => done());
    await new Promise((done) => setTimeout(done, 200));
    expect(n).toBe(4);
  });

  it("keeps uploading while the Batch does not load, and shows it when somebody else has started it", async () => {
    const { client } = await open();
    const answer: (() => void)[] = [];
    server.use(http.post(`${V1}/companies/c1/reports`, async () => {
      await new Promise<void>((done) => answer.push(done));
      return added();
    }));
    await choose(...[2016, 2018, 2020, 2022, 2024].map((y) => `acme-${y}.pdf`));
    await userEvent.click(screen.getByRole("button", { name: "Upload 5 PDFs" }));
    await waitFor(() => expect(answer).toHaveLength(4));
    server.use(http.get(ONE, () => HttpResponse.json({ detail: "away" }, { status: 503 })));
    await client.resetQueries({ queryKey: ["processing"] }).catch(() => undefined);
    expect(await screen.findByText("The Batch did not load")).toBeInTheDocument();
    answer[0]();
    await waitFor(() => expect(answer).toHaveLength(5));
    server.use(http.get(ONE, () => HttpResponse.json(batchDetail([batchReport(9)], { status: "running" }))));
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    await screen.findByRole("button", { name: "Pause" });
    expect(uploads().getAllByRole("listitem")).toHaveLength(5);
  });

  it("says that chosen PDFs were not uploaded when somebody else has started the Batch", async () => {
    const { client } = await open();
    await choose("acme-2026.pdf");
    server.use(http.get(ONE, () => HttpResponse.json(batchDetail([batchReport(9)], { status: "running" }))));
    await client.invalidateQueries({ queryKey: ["processing"] });
    expect(await screen.findByText("The Batch was started before these were uploaded, so they are not in it: acme-2026.pdf.")).toBeInTheDocument();
  });

  it("does not forget PDFs that were chosen and not uploaded", async () => {
    await open();
    await choose("acme-2026.pdf");
    expect(screen.getByRole("button", { name: "Start" })).toBeDisabled();
    expect(screen.getByText("Chosen but not uploaded: acme-2026.pdf. Upload or remove it first.")).toBeInTheDocument();

    const ask = vi.spyOn(window, "confirm").mockReturnValue(false);
    const borg = async () => {
      await userEvent.click(screen.getByRole("combobox", { name: /Company/ }));
      await userEvent.click(await screen.findByRole("option", { name: /Borg/ }));
    };
    await borg();
    expect(ask).toHaveBeenCalledTimes(1);
    expect(screen.getByLabelText("Annual report PDFs of Acme")).toBeInTheDocument();
    ask.mockReturnValue(true);
    await borg();
    expect(await screen.findByLabelText("Annual report PDFs of Borg")).toBeInTheDocument();
    expect(screen.queryByText(/^Chosen but not uploaded/)).toBeNull();
    ask.mockRestore();
  });
});
