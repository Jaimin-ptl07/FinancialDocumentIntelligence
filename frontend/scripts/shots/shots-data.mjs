// Schemas & Extraction screenshots (Phase 6).

const fail = (detail) => ({ __raw: { status: 500, contentType: "application/json", body: JSON.stringify({ detail }) } });

export const shots = [
  { name: "schemas-list", path: "/schemas" },
  { name: "schemas-workspace", path: "/schemas/s-it" },
  {
    name: "schemas-extraction",
    path: "/schemas/s-it?tab=extraction",
    viewport: { width: 1440, height: 1100 },
    act: async (page) => {
      await page.getByRole("button", { name: /^Why run b93f02a7/ }).click();
    },
  },
  { name: "schemas-versions", path: "/schemas/s-it?tab=versions", themes: ["light"] },
  {
    name: "schemas-empty",
    path: "/schemas",
    themes: ["light"],
    routes: [["GET", /^\/api\/v1\/extraction-schemas$/, { schemas: [] }]],
  },
  {
    name: "schemas-error",
    path: "/schemas/s-it?tab=extraction",
    themes: ["light"],
    settle: 3500,
    routes: [["GET", /^\/api\/v1\/extractions$/, fail("The extraction service is not reachable. Nothing was lost; try again in a moment.")]],
  },
];
