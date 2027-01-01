import { defineConfig, devices } from "@playwright/test";

/** End-to-end browser tests of the three design workflows (S9, #38) against
 *  a RUNNING compose stack -- opt-in, like the backend's `e2e` marker. They
 *  skip unless E2E_BASE_URL (the frontend), E2E_EMAIL and E2E_PASSWORD (an
 *  Invitee) are set, and they spend real Azure calls (research, extraction),
 *  so CI does not run them:
 *
 *    E2E_BASE_URL=http://localhost:3000 E2E_EMAIL=... E2E_PASSWORD=... pnpm run e2e
 *
 *  E2E_COMPANY names a Company with ingested Reports (default "Reliance"). */
export default defineConfig({
  testDir: "./e2e",
  timeout: 15 * 60_000,
  expect: { timeout: 30_000 },
  retries: 0,
  workers: 1,
  reporter: [["list"]],
  use: {
    baseURL: process.env.E2E_BASE_URL,
    trace: "retain-on-failure",
  },
  projects: [
    { name: "chromium", use: { ...devices["Desktop Chrome"], channel: process.env.PW_CHANNEL, viewport: { width: 1440, height: 900 } } },
  ],
});
