// The Batch screen (#229): the list, a Batch in each state, and the questions before money is spent.

import { batch, batchReport, batchRoute, detail, listRoute } from "./fixtures-batches.mjs";
import { processingIn } from "./fixtures-processing.mjs";

const DESKTOP = { width: 1440, height: 900 };
const PHONE = { width: 375, height: 740 };
const both = (name, shot) => [
  { fullPage: true, ...shot, name: `batch-${name}-desktop`, viewport: DESKTOP },
  { fullPage: true, ...shot, name: `batch-${name}-phone`, viewport: PHONE },
];

const waiting = ["TCS-2024-25.pdf", "Infosys-2024-25.pdf", "Wipro-Integrated-Annual-Report-2024-25.pdf"].map((n) => batchReport(n));
const mixed = [
  batchReport("TCS-2024-25.pdf", { outcome: "complete", minutes: 38, cost_inr: 412, processing: processingIn("finished") }),
  batchReport("Infosys-2024-25.pdf", { outcome: "stopped", minutes: 12, cost_inr: 0, processing: processingIn("stopped") }),
  batchReport("Wipro-Integrated-Annual-Report-2024-25.pdf", { minutes: 4, cost_inr: 288, processing: processingIn("processing") }),
  batchReport("HCL-2024-25.pdf"),
  batchReport("Old-copy.pdf", { doc_id: null, outcome: "cancelled", cost_inr: 9.5, processing: null }),
];
const draft = detail(waiting);
const atLimit = { status: "paused", pause_reason: "spending_limit", spent_inr: 4990, more_needed_inr: 326.5 };

const one = (answer, press, opened) => ({
  path: "/processing/b-it",
  routes: [batchRoute(answer)],
  act: async (page) => {
    await page.getByRole("heading", { level: 1, name: answer.name }).waitFor();
    if (press) await page.getByRole("button", { name: press }).first().click();
    if (opened) await page.getByRole(opened).first().waitFor();
  },
});

export const shots = [
  ...both("list", { path: "/processing", act: (page) => page.getByRole("link", { name: "Cement" }).waitFor() }),
  ...both("none", { path: "/processing", routes: [listRoute([])], act: (page) => page.getByText("No Batches yet").waitFor() }),
  ...both("new", {
    path: "/processing", fullPage: false,
    act: async (page) => {
      await page.getByRole("button", { name: "New Batch" }).click();
      await page.getByRole("dialog").waitFor();
    },
  }),
  ...both("draft-empty", one(batch({ reports: [] }))),
  ...both("draft", {
    ...one(draft),
    act: async (page) => {
      await page.getByRole("combobox", { name: /Company/ }).click();
      await page.getByRole("option").first().click();
      await page.getByText("Reports FDI holds already").waitFor();
      await page.locator('input[type="file"]').setInputFiles(
        { name: "Annual-Report-2024-25.pdf", mimeType: "application/pdf", buffer: Buffer.from("%PDF-1.7") });
    },
  }),
  ...both("start", { ...one(draft, /^Start$/, "dialog"), fullPage: false }),
  ...both("running", one(detail(mixed, { status: "running", spent_inr: 709.5, started_at: "2027-01-01T10:05:00Z" }))),
  ...both("retry", one(detail(mixed, { status: "running", spent_inr: 709.5 }), /^Retry Infosys/)),
  ...both("paused", one(detail(mixed, { status: "paused", pause_reason: "person", spent_inr: 709.5 }))),
  ...both("limit", one(detail(mixed, atLimit))),
  ...both("raise", { ...one(detail(mixed, atLimit), "Raise the limit", "dialog"), fullPage: false }),
  ...both("finished", one(detail(mixed.slice(0, 2), { status: "finished", spent_inr: 412, finished_at: "2027-01-01T11:05:00Z" }))),
];
