import { expect, test } from "@playwright/test";

import { openCompany, requireStack, signIn } from "./support";

/** Workflow C: compare Fiscal years with a Metric and inspect a source. */
test.describe("Workflow C: comparison", () => {
  requireStack();

  test("compares Fiscal years and opens an input on its page", async ({ page }) => {
    await signIn(page);
    await openCompany(page);
    await page.getByRole("navigation", { name: "Company sections" }).getByRole("link", { name: "Financials", exact: true }).click();
    await expect(page.getByRole("table").first()).toBeVisible();

    await page.getByLabel("Metric").selectOption({ index: 1 });
    await page.getByRole("button", { name: "Calculate" }).click();
    const card = page.getByRole("article").first();
    await expect(card).toBeVisible();
    await card.getByRole("button", { name: /on its page$/ }).first().click();
    await expect(page.getByRole("region", { name: "Evidence" })).toBeVisible();
    await expect(page.locator("canvas").first()).toBeVisible();
  });
});
