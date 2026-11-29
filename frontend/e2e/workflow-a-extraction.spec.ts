import { expect, test } from "@playwright/test";

import { openCompany, requireStack, signIn } from "./support";

/** Workflow A: add a Field, extract it from a Company's Reports, review a value. */
test.describe("Workflow A: extraction", () => {
  requireStack();

  test("adds a Field, extracts it, and reviews a value", async ({ page }) => {
    await signIn(page);
    const stamp = Date.now();
    const field = `E2E field ${stamp}`;

    // A schema of the Invitee's own, started from a published one.
    await page.goto("/schemas");
    await page.getByLabel("New schema").fill(`E2E schema ${stamp}`);
    await page.getByLabel("Start from").selectOption({ index: 1 });
    await page.getByRole("button", { name: "Create" }).click();
    await page.getByRole("button", { name: "Add a Field" }).click();
    const form = page.getByRole("form", { name: "New Field" });
    await form.getByLabel("Name").fill(field);
    await form.getByLabel("How to read it").fill("Revenue from operations as printed in the Statement of Profit and Loss.");
    await form.getByRole("button", { name: "Save to draft" }).click();
    await expect(page.getByRole("cell", { name: field })).toBeVisible();
    await page.getByRole("button", { name: "Publish" }).click();
    await expect(page.getByText("The draft matches the published version")).toBeVisible();

    await openCompany(page);
    await page.getByRole("navigation", { name: "Company sections" }).getByRole("link", { name: "Extraction" }).click();
    await page.getByRole("button", { name: "Start an extraction" }).click();
    await page.getByRole("button", { name: "Check what it will cost" }).click();
    await expect(page.getByText(/will be read \(and cost\)/)).toBeVisible();
    await page.getByRole("button", { name: "Start", exact: true }).click();
    await expect(page.getByText(/Run (succeeded|partial)/)).toBeVisible({ timeout: 10 * 60_000 });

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
