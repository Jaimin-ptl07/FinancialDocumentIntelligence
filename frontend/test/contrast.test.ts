/** Design system v2 (#82, ADR-0017): every token pair the interface draws
 *  text or a control boundary with passes WCAG 2.2 AA in BOTH themes.
 *
 *  Reads the tokens straight out of app/globals.css, so a palette change that
 *  breaks contrast fails here rather than in someone's eyes:
 *  - text pairs (body copy, labels, state words)     >= 4.5:1  (SC 1.4.3)
 *  - non-text pairs (control borders, focus, rings)  >= 3:1    (SC 1.4.11)
 *  The light theme is `:root`; the dark theme is `:root` overlaid with the
 *  `[data-theme="dark"]` block, which must equal the prefers-color-scheme
 *  block exactly (the OS preference and the toggle mean the same thing). */

import { readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";

const CSS = readFileSync(path.resolve(__dirname, "..", "app", "globals.css"), "utf8").replace(
  /\/\*[\s\S]*?\*\//g,
  "",
);

/** The declarations of the first rule whose selector is exactly `selector`. */
function block(selector: string): Record<string, string> {
  const at = CSS.indexOf(`${selector} {`);
  if (at < 0) throw new Error(`no ${selector} block in globals.css`);
  const open = CSS.indexOf("{", at);
  const close = CSS.indexOf("}", open);
  const out: Record<string, string> = {};
  for (const m of CSS.slice(open + 1, close).matchAll(/(--[\w-]+)\s*:\s*([^;]+);/g)) {
    out[m[1]] = m[2].trim();
  }
  return out;
}

const light = block(":root");
const darkToggle = block(':root[data-theme="dark"]');
const darkMedia = block(':root:not([data-theme="light"])');
const themes = { light, dark: { ...light, ...darkToggle } } as const;

function hex(theme: Record<string, string>, token: string): string {
  let value = theme[token];
  // Follow one level of `var(--x)` aliasing.
  const alias = value?.match(/^var\((--[\w-]+)\)$/);
  if (alias) value = theme[alias[1]];
  if (!value || !/^#[0-9a-f]{6}$/i.test(value)) {
    throw new Error(`${token} is not a 6-digit hex colour (got ${value})`);
  }
  return value;
}

function luminance(colour: string): number {
  const [r, g, b] = [1, 3, 5].map((i) => {
    const c = parseInt(colour.slice(i, i + 2), 16) / 255;
    return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

function contrast(a: string, b: string): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}

const SURFACES = ["--paper", "--leaf", "--leaf-2", "--raised"];
const STATES = ["running", "awaiting", "failed", "verified"];

const TEXT_PAIRS: [string, string][] = [
  ...["--ink", "--ink-soft", "--ink-faint"].flatMap((fg) => SURFACES.map((bg) => [fg, bg] as [string, string])),
  // The primary button: leaf-coloured words on an ink fill.
  ["--leaf", "--ink"],
  ...STATES.flatMap((s) => [
    [`--state-${s}-fg`, `--state-${s}-bg`] as [string, string],
    [`--state-${s}-fg`, "--leaf"] as [string, string],
    [`--state-${s}-fg`, "--raised"] as [string, string],
  ]),
];

const NON_TEXT_PAIRS: [string, string][] = [
  ["--line-strong", "--leaf"],
  ["--line-strong", "--paper"],
  ...["--paper", "--leaf", "--leaf-2", "--raised"].map((bg) => ["--focus", bg] as [string, string]),
  ...STATES.flatMap((s) => [
    [`--state-${s}-line`, "--leaf"] as [string, string],
    [`--state-${s}-line`, "--raised"] as [string, string],
  ]),
];

describe("design system v2 contrast", () => {
  it("defines the dark theme once: the OS preference and the toggle agree", () => {
    expect(darkMedia).toEqual(darkToggle);
  });

  it("defines a state token triple for every state", () => {
    for (const s of STATES) {
      for (const part of ["fg", "bg", "line"]) {
        expect(light[`--state-${s}-${part}`], `--state-${s}-${part}`).toBeDefined();
        expect(darkToggle[`--state-${s}-${part}`], `dark --state-${s}-${part}`).toBeDefined();
      }
    }
  });

  for (const [name, theme] of Object.entries(themes)) {
    it(`${name}: every text pair is at least 4.5:1`, () => {
      const failures = TEXT_PAIRS.map(([fg, bg]) => ({
        pair: `${fg} on ${bg}`,
        ratio: contrast(hex(theme, fg), hex(theme, bg)),
      })).filter((p) => p.ratio < 4.5);
      expect(failures).toEqual([]);
    });

    it(`${name}: every control boundary and ring is at least 3:1`, () => {
      const failures = NON_TEXT_PAIRS.map(([fg, bg]) => ({
        pair: `${fg} on ${bg}`,
        ratio: contrast(hex(theme, fg), hex(theme, bg)),
      })).filter((p) => p.ratio < 3);
      expect(failures).toEqual([]);
    });
  }

  it("keeps the focus ring off the tether", () => {
    expect(CSS).toMatch(/:focus-visible\s*{[^}]*var\(--focus\)/);
    expect(CSS).not.toMatch(/outline[^;]*var\(--tether\)/);
  });
});
