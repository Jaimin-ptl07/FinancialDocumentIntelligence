// Screenshots of the signed-in app without a backend: every API call is
// answered from scripts/shots/fixtures.mjs, including the session refresh,
// so no credentials are involved.
//
//   node scripts/shots/run.mjs <out-dir> [name-filter]
//   (a shot's name must contain the filter; without one, all are taken)
//
//   AXE=1 node scripts/shots/run.mjs <out-dir> [name-filter]
//   runs axe-core (WCAG 2 A and AA) on each screen instead of saving a
//   picture, and exits non-zero if any screen has a violation.
//
// Needs the dev server (BASE, default http://localhost:3100) and a Chromium
// (the installed Edge is used: PW_CHANNEL=msedge by default).

import { mkdirSync, readdirSync } from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

import { chromium } from "@playwright/test";

// Every fixtures*.mjs (export `routes`) and shots*.mjs (export `shots`) in
// this folder takes part, so each area of the app keeps its own pair.
// Area files load first: their routes win over the shared ones.
const here = path.dirname(fileURLToPath(import.meta.url));
const load = async (prefix, key) => {
  const files = readdirSync(here).filter((f) => f.startsWith(prefix) && f.endsWith(".mjs"));
  files.sort((a, b) => (a === `${prefix}.mjs` ? 1 : b === `${prefix}.mjs` ? -1 : a.localeCompare(b)));
  const parts = await Promise.all(files.map((f) => import(pathToFileURL(path.join(here, f)).href)));
  return parts.flatMap((m) => m[key] ?? []);
};
const routes = await load("fixtures", "routes");
const shots = await load("shots", "shots");

const BASE = process.env.BASE ?? "http://localhost:3100";
const API = process.env.API ?? "http://localhost:8000";
const out = path.resolve(process.argv[2] ?? "shots-out");
const only = process.argv[3];
mkdirSync(out, { recursive: true });

const cors = {
  "access-control-allow-origin": BASE,
  "access-control-allow-credentials": "true",
  "access-control-allow-headers": "authorization,content-type,last-event-id",
  "access-control-allow-methods": "GET,POST,PUT,PATCH,DELETE,OPTIONS",
};

const AXE = process.env.AXE === "1";
// axe-core arrives with the test tooling but is not a direct dependency, so
// fall back to pnpm's store when it cannot be resolved by name.
function findAxe() {
  try {
    return createRequire(import.meta.url).resolve("axe-core/axe.min.js");
  } catch {
    const store = path.resolve(here, "../../node_modules/.pnpm");
    const dir = readdirSync(store).filter((d) => d.startsWith("axe-core@")).sort().pop();
    if (!dir) throw new Error("axe-core is not installed");
    return path.join(store, dir, "node_modules/axe-core/axe.min.js");
  }
}
const axeSource = AXE ? findAxe() : null;
let violations = 0;

const browser = await chromium.launch({ channel: process.env.PW_CHANNEL ?? "msedge" });
const missing = new Set();
let failed = 0;

for (const shot of shots) {
  if (only && !shot.name.includes(only)) continue;
  for (const theme of shot.themes ?? ["light", "dark"]) {
    const context = await browser.newContext({
      viewport: shot.viewport ?? { width: 1440, height: 900 },
      colorScheme: theme,
      reducedMotion: "reduce",
    });
    await context.addInitScript(
      ([t, storage]) => {
        localStorage.setItem("fdi-theme", t);
        for (const [k, v] of Object.entries(storage)) localStorage.setItem(k, v);
      },
      [theme, shot.storage ?? {}],
    );
    const page = await context.newPage();
    page.on("pageerror", (e) => console.log(`  [pageerror] ${shot.name}: ${e.message}`));
    page.on("console", (m) => {
      if (m.type() === "error" && !/404|Failed to load resource/.test(m.text())) console.log(`  [console] ${shot.name}: ${m.text().slice(0, 300)}`);
    });
    await page.route(`${API}/**`, async (route) => {
      const req = route.request();
      if (req.method() === "OPTIONS") return route.fulfill({ status: 204, headers: cors });
      const url = new URL(req.url());
      for (const [method, pattern, body] of [...(shot.routes ?? []), ...routes]) {
        const m = method === req.method() && url.pathname.match(pattern);
        if (!m) continue;
        const value = typeof body === "function" ? body(url, m, req) : body;
        if (value && value.__raw) return route.fulfill({ ...value.__raw, headers: { ...cors, ...(value.__raw.headers ?? {}) } });
        if (value === null) return route.fulfill({ status: 204, headers: cors });
        return route.fulfill({ status: 200, headers: cors, contentType: "application/json", body: JSON.stringify(value) });
      }
      missing.add(`${req.method()} ${url.pathname}`);
      return route.fulfill({ status: 404, headers: cors, contentType: "application/json", body: JSON.stringify({ detail: "No fixture for this call." }) });
    });
    try {
      await page.goto(`${BASE}${shot.path}`, { waitUntil: "networkidle" });
      // The dev-only Next.js badge is not part of the app.
      await page.addStyleTag({ content: "nextjs-portal{display:none!important}" });
      if (shot.act) await shot.act(page);
      await page.waitForTimeout(shot.settle ?? 350);
      if (AXE) {
        await page.addScriptTag({ path: axeSource });
        const result = await page.evaluate(() =>
          axe.run(document, { runOnly: { type: "tag", values: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"] } }),
        );
        const found = result.violations;
        violations += found.length;
        console.log(`${found.length ? "AXE" : "ok "} ${shot.name}-${theme}${found.length ? `: ${found.length} rule(s)` : ""}`);
        for (const v of found) {
          console.log(`    ${v.id} (${v.impact}): ${v.help}`);
          for (const n of v.nodes.slice(0, 3)) console.log(`      ${n.target.join(" ")}  ${(n.failureSummary ?? "").split("\n").slice(1, 2).join("").trim()}`);
        }
      } else {
        const file = path.join(out, `${shot.name}-${theme}.png`);
        await page.screenshot({ path: file, fullPage: shot.fullPage ?? false });
        console.log(`ok  ${path.basename(file)}`);
      }
    } catch (e) {
      failed += 1;
      console.log(`ERR ${shot.name}-${theme}: ${String(e.message).split("\n")[0]}`);
    }
    await context.close();
  }
}
await browser.close();
if (missing.size) console.log(`\nNo fixture for:\n  ${[...missing].sort().join("\n  ")}`);
if (AXE) console.log(`\naxe: ${violations} violation(s) in total`);
process.exit(failed || violations ? 1 : 0);
