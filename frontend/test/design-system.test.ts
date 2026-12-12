/** The design-system guard (ADR-0028): components and pages use tokens only.
 *
 *  - No literal colour (`#abc`, `rgb()`, `hsl()`): colours are `var(--…)`
 *    tokens from app/globals.css, or the Tailwind utilities mapped to them,
 *    so both themes hold.
 *  - No raw font size (`12px`, `0.8rem`, a bare number): sizes are the
 *    `--text-*` scale.
 *  - No arbitrary Tailwind value that smuggles a literal past the tokens
 *    (`w-[237px]`, `text-[#333]`, `p-[0.3rem]`). Naming a token is fine:
 *    `w-(--rail-w)`, `h-[var(--chrome-h)]`.
 *  - No stock Tailwind palette (`bg-red-500`, `text-white`): the theme
 *    switches it off, so such a class would silently do nothing. */

import { readdirSync, readFileSync, statSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";

const ROOT = path.resolve(__dirname, "..");
const SCANNED = ["app", "components"];

function sources(): string[] {
  const out: string[] = [];
  const walk = (dir: string) => {
    for (const name of readdirSync(dir)) {
      const full = path.join(dir, name);
      if (statSync(full).isDirectory()) walk(full);
      else if (/\.tsx?$/.test(name) && !/\.test\.tsx?$/.test(name)) out.push(full);
    }
  };
  SCANNED.forEach((d) => walk(path.join(ROOT, d)));
  return out;
}

/** Code without its comments. */
const code = (text: string) => text.replace(/\/\*[\s\S]*?\*\//g, "").replace(/(^|[^:"'`])\/\/.*$/gm, "$1");

const rel = (file: string) => path.relative(ROOT, file).split(path.sep).join("/");

const STOCK_PALETTE =
  /\b(?:bg|text|border|ring|outline|fill|stroke|divide|from|to|via|shadow|decoration|accent|caret)-(?:white|black|(?:slate|gray|zinc|neutral|stone|red|orange|amber|yellow|lime|green|emerald|teal|cyan|sky|blue|indigo|violet|purple|fuchsia|pink|rose)-\d{2,3})\b/g;

describe("the design system", () => {
  const files = sources().map((f) => ({ file: rel(f), text: code(readFileSync(f, "utf8")) }));

  it("scans the components and pages", () => {
    expect(files.length).toBeGreaterThan(40);
  });

  it("uses no literal colours", () => {
    const offenders = files.flatMap(({ file, text }) =>
      [...text.matchAll(/(?:["'`\s(:])(#[0-9a-fA-F]{3,8})\b|\b(rgba?|hsla?)\(/g)]
        // `#` inside a URL fragment or an id selector is not a colour.
        .filter((m) => !/href|id=/.test(text.slice(Math.max(0, m.index! - 12), m.index!)))
        .map((m) => `${file}: ${m[0].trim()}`),
    );
    expect(offenders).toEqual([]);
  });

  it("uses no raw font sizes", () => {
    const offenders = files.flatMap(({ file, text }) =>
      [...text.matchAll(/fontSize:\s*(?:["'`]\s*-?[\d.]+\s*(?:px|rem)\s*["'`]|-?[\d.]+\s*[,}])/g)].map(
        (m) => `${file}: ${m[0]}`,
      ),
    );
    expect(offenders).toEqual([]);
  });

  it("uses no arbitrary Tailwind values that carry a literal", () => {
    const offenders = files.flatMap(({ file, text }) =>
      [...text.matchAll(/[\w:/-]+-\[(?!var\(|calc\(|--)[^\]]*\]/g)]
        // Grid templates and selectors are structure, not a size or colour.
        .filter((m) => !/^(?:[\w-]+:)*(?:grid-cols|grid-rows|col|row|content|data|aria|group|peer|has|supports|\[&)/.test(m[0]))
        .map((m) => `${file}: ${m[0]}`),
    );
    expect(offenders).toEqual([]);
  });

  it("uses no stock Tailwind palette", () => {
    const offenders = files.flatMap(({ file, text }) => [...text.matchAll(STOCK_PALETTE)].map((m) => `${file}: ${m[0]}`));
    expect(offenders).toEqual([]);
  });
});
