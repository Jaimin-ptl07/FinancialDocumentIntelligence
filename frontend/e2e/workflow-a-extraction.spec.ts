import { expect, test } from "@playwright/test";

import { COMPANY, requireStack, signIn } from "./support";

/** Workflow A: add a Field, extract it from a Company's filings from the
 *  schema's Extraction tab (#87), review a value. */
test.describe("Workflow A: extraction", () => {
  requireStack();

  test("adds a Field, extracts it, and reviews a value", async ({ page }) => {
    await signIn(page);
    const stamp = Date.now();
    const field = `E2E field ${stamp}`;

    // A schema of the Invitee's own: a fork of FDI's standard (system) schema.
    await page.goto("/schemas");
    await page.getByRole("button", { name: "Fork FDI standard" }).click();
    const fork = page.getByRole("dialog", { name: "Fork FDI standard" });
    await fork.getByLabel("Name").fill(`E2E schema ${stamp}`);
    await fork.getByRole("button", { name: "Fork" }).click();
    await page.getByRole("button", { name: "Add a Field" }).click();
    await page.getByLabel("Label").fill(field);
    await page.getByLabel("How to read it").fill("Revenue from operations as printed in the Statement of Profit and Loss.");
    await page.getByRole("button", { name: "Save draft" }).click();
    await expect(page.getByRole("button", { name: new RegExp(field) })).toBeVisible();
    await page.getByRole("button", { name: "Publish as v1" }).click();
    await page.getByRole("dialog", { name: "Publish as v1" }).getByLabel("Change note").fill("E2E: adds one Field");
    await page.getByRole("button", { name: "Publish v1" }).click();
    await expect(page.getByText("No changes since v1")).toBeVisible();

    // Run it from the schema's Extraction tab over one of the Company's filings.
    await page.getByRole("tab", { name: "Extraction" }).click();
    await page.getByRole("button", { name: "New run" }).click();
    const panel = page.getByRole("region", { name: "Run extraction" });
    await panel.getByLabel("Find a Company").fill(COMPANY);
    await panel.getByRole("checkbox", { name: new RegExp(COMPANY, "i") }).first().check();
    await panel.getByRole("group", { name: /^Filings of / }).getByRole("checkbox").first().check();
    await panel.getByRole("button", { name: "Check what it will read" }).click();
    await expect(panel.getByText(/will be read \(and cost\)/)).toBeVisible();
    await panel.getByRole("button", { name: "Start run" }).click();
    await expect(page.getByRole("table", { name: "Extraction runs of this schema" }).getByText(/Succeeded|Partly failed/))
      .toBeVisible({ timeout: 10 * 60_000 });

    // Open a value where it was read, then review one if any waits.
    await page.getByRole("button", { name: /^Show .* on its page$/ }).first().click();
    await expect(page.getByRole("region", { name: "Evidence" })).toBeVisible();
    const accept = page.getByRole("button", { name: /^Accept / }).first();
    if (await accept.isVisible()) {
      await accept.click();
      await expect(page.getByText("Accepted").first()).toBeVisible();
    }
  });
});
