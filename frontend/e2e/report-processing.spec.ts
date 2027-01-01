import { readFileSync } from "node:fs";
import path from "node:path";

import { expect, type Page, test } from "@playwright/test";

import { mockProcessingApi } from "./mockProcessingApi";
import { requireStack, signIn } from "./support";

/** What a person sees of a Report's processing, and Retry (#225).
 *
 *  Against the processing harness, a fake Azure and so no cost; in one terminal
 *  each, from backend/ and twice from frontend/ (serve.py prints the exact values):
 *
 *    uv run python -m tests.harness.processing.serve
 *    NEXT_PUBLIC_API_URL=... pnpm dev --port 3100
 *    E2E_BASE_URL=http://localhost:3100 E2E_EMAIL=... E2E_PASSWORD=... pnpm e2e report-processing
 *
 *  Its first OCR request is refused, hence the order of the tests, and a fresh
 *  harness for every run. `E2E_MOCK_API=1` with only E2E_BASE_URL runs the
 *  journey against made-up answers: it then proves the screen, not the product. */
const MOCKED = process.env.E2E_MOCK_API === "1";
const COMPANY = "Meridian Harness Components Limited";
const PDF = readFileSync(path.resolve(__dirname, "../../backend/tests/harness/processing/report.pdf"));
const PROCESSED = 10 * 60_000;

/** Uploads the made-up report under a name that says its Fiscal year. Each has
 *  other bytes: the same file twice is one Report. */
async function upload(page: Page, name: string) {
  await page.goto("/companies");
  await page.getByRole("link", { name: COMPANY, exact: true }).first().click();
  await page.getByRole("navigation", { name: "Company sections" }).getByRole("link", { name: /^Reports/ }).click();
  await page.getByRole("button", { name: "Upload report" }).first().click();
  const drawer = page.getByRole("dialog", { name: "Add filing" });
  await drawer.getByLabel("Annual report PDFs").setInputFiles({
    name, mimeType: "application/pdf", buffer: Buffer.concat([PDF, Buffer.from(`%% ${name} ${Date.now()}\n`)]),
  });
  await drawer.getByRole("button", { name: "Upload filing" }).click();
  // The drawer and the row behind it say the same; follow it in the drawer.
  return drawer.getByRole("group", { name: `Processing of ${name}` });
}

test.describe.serial("a Report's processing on screen", () => {
  if (MOCKED) test.beforeEach(({ page }) => mockProcessingApi(page));
  else requireStack();
  test.beforeEach(async ({ page }) => {
    if (!MOCKED) await signIn(page);
  });

  test("a PDF Azure refuses is Stopped with its reason, and Retry finishes it", async ({ page }) => {
    const report = await upload(page, "meridian-2024-25.pdf");
    await expect(report.getByText("Stopped", { exact: true })).toBeVisible({ timeout: PROCESSED });
    await expect(report.getByText("This PDF could not be read. Upload another copy", { exact: true })).toBeVisible();

    await report.getByRole("button", { name: /^Retry / }).click();
    const question = report.getByRole("group", { name: /cost of this Retry/i });
    await expect(question).toBeFocused();
    await question.getByRole("button", { name: /^Accept the (unknown )?cost and retry$/ }).click();

    await expect(report.getByText(/^(Waiting|Processing)$/)).toBeVisible();
    await expect(report.getByText("Finished", { exact: true })).toBeVisible({ timeout: PROCESSED });
    await expect(report.getByText("Search ready", { exact: true })).toBeVisible();
    await expect(report.getByRole("button", { name: /^Retry / })).toHaveCount(0);
  });

  test("an uploaded Report is processed and finished", async ({ page }) => {
    const report = await upload(page, "meridian-2022-23.pdf");
    await expect(report.getByText("Processing", { exact: true })).toBeVisible({ timeout: PROCESSED });
    await expect(report.getByText("Finished", { exact: true })).toBeVisible({ timeout: PROCESSED });
    await expect(report.getByText("Search ready", { exact: true })).toBeVisible();
    await expect(report.getByText("Figures ready", { exact: true })).toBeVisible();
  });
});
