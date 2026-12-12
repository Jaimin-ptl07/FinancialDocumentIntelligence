// What to photograph. `act` drives the page before the picture is taken.

const key = (k) => async (page) => {
  await page.keyboard.press(k);
};

export const shots = [
  { name: "shell-expanded", path: "/audit" },
  { name: "shell-rail", path: "/audit", storage: { "fdi-rail": "collapsed" }, themes: ["light"] },
  { name: "shell-1024", path: "/audit", viewport: { width: 1024, height: 768 }, themes: ["light"] },
  { name: "palette", path: "/audit", act: key("Control+k") },
  {
    name: "palette-search",
    path: "/audit",
    themes: ["light"],
    act: async (page) => {
      await page.keyboard.press("Control+k");
      await page.keyboard.type("tcs");
      await page.waitForTimeout(500);
    },
  },
  { name: "shortcuts", path: "/audit", themes: ["light"], act: key("?") },
  {
    name: "account-menu",
    path: "/audit",
    act: async (page) => {
      await page.getByRole("button", { name: "Account" }).click();
    },
  },
  {
    name: "workspace-menu",
    path: "/audit",
    themes: ["light"],
    act: async (page) => {
      await page.getByRole("button", { name: /^Workspace:/ }).click();
    },
  },
  { name: "not-found", path: "/nowhere", themes: ["light"] },
];
