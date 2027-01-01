// What happens to a Report (#225): each state on the Reports tab, at desktop and phone width.

import { report } from "./fixtures-company.mjs";
import { STATES, processingIn } from "./fixtures-processing.mjs";

const DESKTOP = { width: 1440, height: 560 };
const PHONE = { width: 375, height: 740 };
const light = ["light"];

const listed = (reports) => [["GET", /^\/api\/v1\/companies\/c-airtel\/reports$/, { reports }]];
const airtel = (state, over = {}) =>
  report({
    doc_id: `d-${state}`, company_id: "c-airtel", filename: "Bharti-Airtel-Integrated-Report-2025-26.pdf",
    processing: processingIn(state), ...over,
  });

const both = (name, shot) => [
  { ...shot, name: `processing-${name}-desktop`, viewport: DESKTOP, themes: light },
  { ...shot, name: `processing-${name}-phone`, viewport: PHONE, themes: light },
];
const reportsTab = { path: "/companies/c-airtel/reports" };
const all = STATES.map((state, i) =>
  airtel(state, { filename: `Annual-Report-${2026 - i}.pdf`, fiscal_year: `FY${2025 - i}-${26 - i}` }),
);

export const shots = [
  ...STATES.flatMap((state) => both(state.replaceAll("_", "-"), { ...reportsTab, routes: listed([airtel(state)]) })),
  ...both("question", {
    ...reportsTab,
    routes: listed([airtel("stopped")]),
    act: (page) => page.getByRole("button", { name: /^Retry / }).click(),
  }),
  ...both("unknown-cost", {
    ...reportsTab,
    routes: listed([airtel("update_failed")]),
    act: (page) => page.getByRole("button", { name: /^Retry / }).click(),
  }),
  ...both("steps", {
    ...reportsTab,
    fullPage: true,
    routes: listed([airtel("with_gaps")]),
    act: (page) => page.getByRole("button", { name: /^Steps of / }).click(),
  }),
  ...both("overview", { path: "/companies/c-airtel", fullPage: true, routes: listed(all.slice(0, 4)) }),
  ...both("preview", {
    path: "/companies?preview=c-airtel", routes: listed(all),
    act: (page) => page.getByRole("button", { name: /^Retry .*2020/ }).scrollIntoViewIfNeeded(),
  }),
  { ...reportsTab, name: "processing-all", fullPage: true, routes: listed(all) },
];
