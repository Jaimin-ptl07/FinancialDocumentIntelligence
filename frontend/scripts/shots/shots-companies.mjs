// Companies list (Phase 3): what to photograph.

const tableReady = async (page) => {
  await page.getByRole("table", { name: "Companies" }).getByRole("link").first().waitFor();
  // The per-row lookups (exchange codes, extraction status) settle.
  await page.waitForTimeout(900);
};

const unavailable = { __raw: { status: 503, contentType: "application/json", body: JSON.stringify({ detail: "The database is restarting. Try again in a moment." }) } };

export const shots = [
  { name: "companies-list", path: "/companies", act: tableReady },
  { name: "companies-filtered", path: "/companies?sector=IT+services&status=extracted", act: tableReady },
  { name: "companies-preview", path: "/companies?preview=c-tcs", act: async (page) => {
    await tableReady(page);
    await page.getByRole("dialog").getByText("Latest figures").waitFor();
  } },
  {
    name: "companies-columns",
    path: "/companies",
    themes: ["light"],
    act: async (page) => {
      await tableReady(page);
      await page.getByRole("button", { name: "Columns" }).click();
    },
  },
  {
    name: "companies-row-actions",
    path: "/companies",
    themes: ["light"],
    act: async (page) => {
      await tableReady(page);
      await page.getByRole("row", { name: /Infosys/ }).hover();
      await page.getByRole("link", { name: "Research Infosys Limited" }).hover();
      await page.waitForTimeout(600);
    },
  },
  {
    name: "companies-workspace",
    path: "/companies?workspace=w-it",
    themes: ["light"],
    act: async (page) => {
      await tableReady(page);
      await page.getByRole("group", { name: "Filters" }).getByRole("button", { name: /^Workspace/ }).click();
    },
  },
  {
    name: "companies-empty",
    path: "/companies",
    themes: ["light"],
    routes: [
      ["GET", /^\/api\/v1\/companies$/, { companies: [] }],
      ["GET", /^\/api\/v1\/reports\/awaiting-confirmation$/, { reports: [] }],
    ],
  },
  { name: "companies-no-matches", path: "/companies?q=zomato&sector=Banking", themes: ["light"] },
  {
    name: "companies-loading",
    path: "/companies",
    themes: ["light"],
    act: async (page) => {
      // The list call never answers, so the skeleton stays up.
      await page.route(/\/api\/v1\/companies(\?.*)?$/, () => undefined);
      await page.reload({ waitUntil: "domcontentloaded" });
      await page.addStyleTag({ content: "nextjs-portal{display:none!important}" });
      await page.getByRole("heading", { name: "Companies" }).waitFor();
      await page.waitForTimeout(800);
    },
  },
  {
    name: "companies-error",
    path: "/companies",
    themes: ["light"],
    routes: [["GET", /^\/api\/v1\/companies$/, unavailable]],
    act: async (page) => {
      await page.getByText("Companies did not load").waitFor();
    },
  },
  { name: "companies-1024", path: "/companies", themes: ["light"], viewport: { width: 1024, height: 768 }, act: tableReady },
  { name: "companies-1920", path: "/companies", themes: ["light"], viewport: { width: 1920, height: 1080 }, act: tableReady },
];
