import { expect, test } from "@playwright/test";

import { openCompany, requireStack, signIn } from "./support";

/** Workflow B (design §17.5's acceptance): ask why operating margin
 *  declined, watch the timeline, open a cited figure on its PDF region, save
 *  the session and generate a Research report. */
test.describe("Workflow B: investigation", () => {
  requireStack();

  test("investigates, cites, saves and reports", async ({ page }) => {
    await signIn(page);
    await openCompany(page);
    await page.getByRole("navigation", { name: "Company sections" }).getByRole("link", { name: "Research", exact: true }).click();
    await page.getByLabel("Your question").fill("Why did operating margin decline in the latest Fiscal year?");
    await page.getByRole("button", { name: "Ask" }).click();

    const timeline = page.getByRole("region", { name: "Execution timeline" });
    await expect(timeline.getByText(/Understood the question|Planned/).first()).toBeVisible();
    await expect(timeline.getByText(/Completed|Stopped at its budget/)).toBeVisible({ timeout: 10 * 60_000 });

    const answer = page.getByRole("article", { name: "FDI's answer" }).last();
    await expect(answer).toBeVisible();
    const marks = answer.getByRole("button", { name: /^Show the Evidence for claim/ });
    for (let i = 0; i < (await marks.count()); i++) {
      await marks.nth(i).click();
      await expect(page.getByRole("region", { name: "Evidence" })).toBeVisible();
      await expect(page.locator("canvas").first()).toBeVisible();
    }

    await page.getByRole("button", { name: "Save as Research session" }).click();
    await expect(page.getByText("Research session", { exact: true }).first()).toBeVisible();
    await page.getByRole("button", { name: "Research reports" }).click();
    await page.getByRole("button", { name: "Generate" }).click();
    await expect(page.getByRole("button", { name: "Download Markdown" })).toBeVisible({ timeout: 10 * 60_000 });
  });
});
