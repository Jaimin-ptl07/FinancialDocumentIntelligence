import { expect, type Page, test } from "@playwright/test";

/** A Company with ingested, processed Reports on the stack under test. */
export const COMPANY = process.env.E2E_COMPANY ?? "Reliance";

/** Skip the file unless a stack and an Invitee are configured: a silent
 *  pass against nothing would prove nothing. */
export function requireStack() {
  test.skip(
    !process.env.E2E_BASE_URL || !process.env.E2E_EMAIL || !process.env.E2E_PASSWORD,
    "set E2E_BASE_URL, E2E_EMAIL and E2E_PASSWORD to run against a compose stack",
  );
}

export async function signIn(page: Page) {
  await page.goto("/login");
  await page.getByLabel("Email").fill(process.env.E2E_EMAIL!);
  await page.getByLabel("Password").fill(process.env.E2E_PASSWORD!);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("navigation", { name: "Sections" })).toBeVisible();
}

/** Open the Company the tests research, from the Companies list. */
export async function openCompany(page: Page) {
  await page.goto("/companies");
  await page.getByLabel("Find a Company").fill(COMPANY);
  await page.getByRole("link", { name: new RegExp(COMPANY, "i") }).first().click();
  await expect(page.getByRole("navigation", { name: "Company sections" })).toBeVisible();
}
