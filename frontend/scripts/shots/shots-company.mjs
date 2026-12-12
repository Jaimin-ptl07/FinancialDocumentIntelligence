// Phase 4: the Company detail screens.

const light = ["light"];
const TCS = "/companies/c-tcs";

export const shots = [
  { name: "company-overview", path: TCS },
  { name: "company-overview-1024", path: TCS, themes: light, viewport: { width: 1024, height: 768 }, fullPage: true },
  { name: "company-overview-1920", path: TCS, themes: light, viewport: { width: 1920, height: 1080 } },
  { name: "company-overview-no-facts", path: "/companies/c-airtel", themes: light },
  { name: "company-overview-no-reports", path: "/companies/c-sun", themes: light },
  { name: "company-reports", path: `${TCS}/reports` },
  { name: "company-reports-states", path: "/companies/c-airtel/reports", themes: light },
  { name: "company-financials", path: `${TCS}/financials`, fullPage: true },
  {
    name: "company-financials-evidence",
    path: `${TCS}/financials`,
    settle: 1500,
    act: async (page) => {
      await page.getByRole("button", { name: /Show Revenue from operations, FY2025-26 on its page/ }).click();
    },
  },
  {
    name: "company-financials-metric",
    path: `${TCS}/financials?concept=PATR`,
    themes: light,
    fullPage: true,
    act: async (page) => {
      await page.getByLabel("Metric").selectOption("pat_margin");
      await page.getByRole("button", { name: "Calculate" }).click();
    },
  },
  { name: "company-research", path: `${TCS}/research`, themes: light },
  { name: "company-activity", path: `${TCS}/activity`, themes: light },
  { name: "company-report-viewer", path: `${TCS}/reports/d-tcs-26`, settle: 1500 },
  {
    name: "company-upload",
    path: `${TCS}/reports`,
    themes: light,
    act: async (page) => {
      await page.getByRole("button", { name: "Upload report" }).click();
    },
  },
];
