import { expect, test } from "@playwright/test";

import { openCompany, requireStack, signIn } from "./support";

/** Workflow B (design §17.5's acceptance; UX3 #84): from a Company's
 *  Research tab start a Conversation about it, watch the answer stream in,
 *  open a cited figure on its PDF region beside the thread, and open the
 *  answer as a Research report. */
test.describe("Workflow B: investigation", () => {
  requireStack();

  test("investigates, streams, cites and reports", async ({ page }) => {
    await signIn(page);
    await openCompany(page);
    await page.getByRole("navigation", { name: "Company sections" }).getByRole("link", { name: "Research", exact: true }).click();
    await page.getByRole("link", { name: "New research about this company" }).click();
    await page.getByLabel("Your question").fill("Why did operating margin decline in the latest Fiscal year?");
    await page.getByLabel("Your question").press("Enter");

    await expect(page.getByRole("status").filter({ hasText: /Working|Waiting/ }).first()).toBeVisible();
    const answer = page.getByRole("article", { name: "FDI's answer" }).last();
    await expect(answer).toBeVisible({ timeout: 10 * 60_000 });
    const marks = answer.getByRole("button", { name: /^Show the Evidence for claim/ });
    for (let i = 0; i < (await marks.count()); i++) {
      await marks.nth(i).click();
      await expect(page.getByRole("complementary", { name: "Evidence" })).toBeVisible();
      await expect(page.locator("canvas").first()).toBeVisible();
    }

    await answer.getByRole("button", { name: "Open as research report" }).click();
    await expect(page.getByRole("complementary", { name: "Research report" })).toBeVisible();
    await expect(page.getByRole("button", { name: "Download Markdown" })).toBeVisible({ timeout: 10 * 60_000 });
  });
});
