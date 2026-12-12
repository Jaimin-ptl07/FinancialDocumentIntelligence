// Research screens. Data comes from fixtures-research.mjs.

const narrow = { width: 1024, height: 768 };
const noEvidence = { "fdi-research-evidence": "closed" };

const tall = { width: 1440, height: 1100 };

// A thread opens at its newest message; the pictures show it from the top.
const top = async (page) => {
  await page.waitForTimeout(700);
  await page.evaluate(() => {
    for (const el of document.querySelectorAll('section[aria-label="Research conversation"] .overflow-y-auto')) el.scrollTop = 0;
  });
};

const openSource = (n) => async (page) => {
  await page.getByRole("button", { name: new RegExp(`source ${n}$`) }).first().click();
  await page.waitForTimeout(1800);
  await top(page);
};

export const shots = [
  { name: "research-new", path: "/research", settle: 600 },
  {
    name: "research-scope-picker",
    path: "/research?company=c-tcs",
    themes: ["light"],
    act: async (page) => {
      await page.getByRole("button", { name: /^Scope:/ }).click();
      await page.waitForTimeout(400);
    },
  },
  { name: "research-answer", path: "/research/v-margin", viewport: tall, storage: noEvidence, act: top },
  { name: "research-answer-evidence", path: "/research/v-margin", viewport: tall, act: openSource(4), settle: 600 },
  { name: "research-plan-running", path: "/research/v-running", themes: ["light"], storage: noEvidence, settle: 900 },
  { name: "research-comparison", path: "/research/v-compare", themes: ["light"], viewport: tall, storage: noEvidence, act: top },
  {
    name: "research-list-menu",
    path: "/research/v-margin",
    themes: ["light"],
    storage: { ...noEvidence, "fdi-research-pins": JSON.stringify(["v-compare", "v-lt"]) },
    act: async (page) => {
      await page.getByRole("button", { name: /^Actions for How has TCS/ }).click();
      await page.waitForTimeout(300);
    },
  },
  { name: "research-run-failed", path: "/research/v-failed", themes: ["light"], storage: noEvidence, settle: 900 },
  { name: "research-session", path: "/research/sessions/s-tcs", themes: ["light"], settle: 900 },
  { name: "research-1024", path: "/research/v-margin", themes: ["light"], viewport: narrow, storage: noEvidence, act: top },
  { name: "research-1024-evidence", path: "/research/v-margin", themes: ["light"], viewport: narrow, act: openSource(4), settle: 600 },
];
