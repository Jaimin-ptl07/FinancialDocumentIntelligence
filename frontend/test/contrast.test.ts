/** The design system's contrast (ADR-0028): every token pair the interface
 *  draws text or a control boundary with passes WCAG 2.2 AA in BOTH themes.
 *
 *  Reads the tokens straight out of app/globals.css, so a palette change that
 *  breaks contrast fails here rather than in someone's eyes:
 *  - text pairs (body copy, labels, meaning words)   >= 4.5:1  (SC 1.4.3)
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

// The tokens, then the legacy names that point at them (declared on the
// root and on every theme scope).
const light = { ...block(":root"), ...block("[data-theme-scope]") };
const darkToggle = block(':root[data-theme="dark"]');
const darkMedia = block(':root:not([data-theme="light"])');
const themes = { light, dark: { ...light, ...darkToggle } } as const;

function hex(theme: Record<string, string>, token: string): string {
  let value = theme[token];
  // Follow `var(--x)` aliasing (the legacy names point at the new tokens).
  for (let hops = 0; hops < 3; hops++) {
    const alias = value?.match(/^var\((--[\w-]+)\)$/);
    if (!alias) break;
    value = theme[alias[1]];
  }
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

const SURFACES = ["--bg", "--surface-1", "--surface-2", "--surface-3"];
/** A meaning's word is read on its own wash and on every surface. */
const MEANINGS = ["positive", "negative", "warning", "verified", "unverified"];
/** A meaning with a rule or ring of its own. */
const BORDERED = ["negative", "warning", "verified", "unverified"];
/** The legacy state triples, until the last screen stops reading them. */
const LEGACY_STATES = ["running", "awaiting", "failed", "verified"];

const pairs = (fgs: string[], bgs: string[]) => fgs.flatMap((fg) => bgs.map((bg) => [fg, bg] as [string, string]));

const TEXT_PAIRS: [string, string][] = [
  ...pairs(["--text-primary", "--text-secondary", "--text-tertiary"], SURFACES),
  // Links and the selected item: accent words on every surface and its wash.
  ...pairs(["--accent"], [...SURFACES, "--accent-subtle"]),
  // The primary button, at rest and hovered.
  ["--accent-fg", "--accent"],
  ["--accent-fg", "--accent-hover"],
  ...MEANINGS.flatMap((m) => pairs([`--${m}`], [...SURFACES, `--${m}-subtle`])),
  ...LEGACY_STATES.flatMap((s) => pairs([`--state-${s}-fg`], [`--state-${s}-bg`, "--leaf", "--raised"])),
];

const NON_TEXT_PAIRS: [string, string][] = [
  ...pairs(["--border-strong", "--focus"], SURFACES),
  ...BORDERED.flatMap((m) => pairs([`--${m}-border`], ["--surface-1", "--surface-3"])),
];

describe("design system contrast", () => {
  it("defines the dark theme once: the OS preference and the toggle agree", () => {
    expect(darkMedia).toEqual(darkToggle);
  });

  it("gives every colour token a dark value", () => {
    const colours = Object.keys(light).filter((k) => /^#[0-9a-f]{6}$/i.test(light[k]) && k !== "--pdf-mark");
    expect(colours.length).toBeGreaterThan(25);
    expect(colours.filter((k) => !(k in darkToggle))).toEqual([]);
  });

  it("uses no pure black and no pure white", () => {
    for (const theme of [light, darkToggle]) {
      const pure = Object.entries(theme).filter(([, v]) => /^#(000000|ffffff|000|fff)$/i.test(v));
      expect(pure).toEqual([]);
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

  it("draws the focus ring with the focus token", () => {
    expect(CSS).toMatch(/:focus-visible\s*{[^}]*var\(--focus\)/);
  });

  it("silences motion for a reader who asked for less of it", () => {
    expect(CSS).toMatch(/prefers-reduced-motion: reduce/);
  });
});
