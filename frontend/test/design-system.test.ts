/** The design-system guard (S9, #38): Monochrome Ledger tokens only, and the
 *  tether reserved for provenance.
 *
 *  - No literal colour (`#abc`, `rgb()`, `hsl()`) in any component or page:
 *    colours are `var(--…)` tokens from app/globals.css, so both themes hold.
 *  - No raw font size (`12px`, `0.8rem`, a bare number): sizes are the
 *    `--text-*` scale.
 *  - `var(--tether)` only in the elements that assert provenance -- the
 *    reference marks, the Evidence panel, the PDF region ring. A button,
 *    link or decoration styled with it is a rejection, whatever hue the
 *    token has today. */

import { readdirSync, readFileSync, statSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";

const ROOT = path.resolve(__dirname, "..");
const SCANNED = ["app", "components"];

/** The provenance elements: the only places the tether may be drawn. */
const TETHER_ALLOWED = new Set([
  "components/data/RefMark.tsx",
  "components/research/CitationMark.tsx",
  "components/evidence/EvidencePanel.tsx",
  "components/viewer/PdfCanvas.tsx",
]);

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

/** Code without its comments: a comment may name `--tether` to explain why
 *  something does NOT use it. */
const code = (text: string) => text.replace(/\/\*[\s\S]*?\*\//g, "").replace(/(^|[^:"'`])\/\/.*$/gm, "$1");

const rel = (file: string) => path.relative(ROOT, file).split(path.sep).join("/");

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

  it("draws the tether only where it asserts provenance", () => {
    const offenders = files
      .filter(({ file, text }) => /var\(--tether\b/.test(text) && !TETHER_ALLOWED.has(file))
      .map(({ file }) => file);
    expect(offenders).toEqual([]);
  });

  it("never gives a button or link the tether as a fill or a colour outside the marks", () => {
    // Inside the allowed files, the tether still belongs to the mark itself:
    // no `btn` class sits on an element styled with it.
    const offenders = files
      .filter(({ file }) => TETHER_ALLOWED.has(file))
      .flatMap(({ file, text }) =>
        [...text.matchAll(/className="[^"]*\bbtn\b[^"]*"[^>]*var\(--tether/g)].map(() => file),
      );
    expect(offenders).toEqual([]);
  });
});
