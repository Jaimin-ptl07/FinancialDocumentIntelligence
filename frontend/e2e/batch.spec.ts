import { readFileSync } from "node:fs";
import path from "node:path";

import { expect, test } from "@playwright/test";

import { mockBatchApi } from "./mockBatchApi";
import { requireStack, signIn } from "./support";

/** An admin's Batch from draft to finished (#229).
 *
 *  Against the processing harness, a fake Azure and so no cost; in one terminal
 *  each, from backend/ and twice from frontend/ (serve.py prints the exact values):
 *
 *    uv run python -m tests.harness.processing.serve --admin
 *    NEXT_PUBLIC_API_URL=... pnpm dev --port 3100
 *    E2E_BASE_URL=http://localhost:3100 E2E_EMAIL=... E2E_PASSWORD=... pnpm e2e batch
 *
 *  Its first OCR request is refused: that is the Report that stops here, so use
 *  a fresh harness for every run. `E2E_MOCK_API=1` with only E2E_BASE_URL runs
 *  the journey against made-up answers: it then proves the screen, not the product. */
const MOCKED = process.env.E2E_MOCK_API === "1";
const COMPANY = "Meridian Harness Components Limited";
const PDF = readFileSync(path.resolve(__dirname, "../../backend/tests/harness/processing/report.pdf"));
const PROCESSED = 12 * 60_000;

// Two years apart: each report also has figures of the year before its own.
const NAMES = ["meridian-2024-25.pdf", "meridian-2022-23.pdf", "meridian-2020-21.pdf"];

test.describe("a Batch on screen", () => {
  if (!MOCKED) requireStack();

  test("is made with three PDFs, started, paused, resumed, and finishes with one stopped Report", async ({ page }) => {
    if (MOCKED) await mockBatchApi(page);
    else await signIn(page);
    const name = `Journey ${Date.now()}`;

    await page.goto("/processing");
    await page.getByRole("button", { name: "New Batch" }).click();
    const draft = page.getByRole("dialog", { name: "New Batch" });
    await draft.getByLabel("Name").fill(name);
    await draft.getByLabel("Spending limit in INR").fill("5,000");
    await draft.getByRole("button", { name: "Create draft" }).click();
    await expect(page.getByRole("heading", { level: 1, name })).toBeVisible();
    await expect(page.getByRole("button", { name: "Start" })).toBeDisabled();

    await page.getByRole("combobox", { name: /Company/ }).click();
    await page.getByRole("option", { name: new RegExp(COMPANY) }).click();
    await page.getByLabel(`Annual report PDFs of ${COMPANY}`).setInputFiles(NAMES.map((file) => ({
      // Each has other bytes: the same file twice is one Report.
      name: file, mimeType: "application/pdf", buffer: Buffer.concat([PDF, Buffer.from(`%% ${file} ${Date.now()}\n`)]),
    })));
    await page.getByRole("button", { name: "Upload 3 PDFs" }).click();
    await expect(page.getByRole("list", { name: "Uploads into the Batch" }).getByText("Added", { exact: true })).toHaveCount(3);

    await page.getByRole("button", { name: "Start", exact: true }).click();
    const question = page.getByRole("dialog", { name: "Start this Batch?" });
    await expect(question.getByText(/at most about ₹/)).toBeVisible();
    await expect(question.getByText(/stops at its limit of ₹5,000\.00/)).toBeVisible();
    await question.getByRole("button", { name: "Start 3 Reports" }).click();

    await page.getByRole("button", { name: "Pause", exact: true }).click();
    await expect(page.getByText(/^Paused by a person/)).toBeVisible();
    await page.getByRole("button", { name: "Resume", exact: true }).click();
    await expect(page.getByText(/^Paused/)).toHaveCount(0);

    const counts = page.getByRole("list", { name: "What became of the Reports" });
    await expect(counts.getByText("Finished 2")).toBeVisible({ timeout: PROCESSED });
    await expect(counts.getByText("Stopped 1")).toBeVisible({ timeout: PROCESSED });
    await expect(page.getByRole("button", { name: /^(Start|Pause|Resume)$/ })).toHaveCount(0);
    await expect(page.getByRole("button", { name: /^Retry meridian-/ })).toHaveCount(1);

    await page.getByRole("navigation", { name: "Breadcrumb" }).getByRole("link", { name: "Processing" }).click();
    const row = page.getByRole("row", { name: new RegExp(name) });
    await expect(row.getByText("Finished", { exact: true })).toBeVisible();
  });
});
