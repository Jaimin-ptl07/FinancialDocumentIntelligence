---
status: accepted
---

# Quiet precision: one accent, semantic tokens, grouped navigation

The frontend redesign (`docs/redesign/PLAN.md`) replaces Monochrome Ledger. It **supersedes the palette, type, marks and navigation-count decisions of ADR-0017**. ADR-0017's redirects, its "contrast is a test" rule and its "a state is never colour alone" rule all stand, as do ADR-0012 and ADR-0019 on what may be drawn as verified.

Monochrome Ledger spent no colour on interaction and set every label and figure in tracked, uppercase mono. In use it read as a terminal: analysts could not tell what was clickable, secondary text was hard to read on pure black, and the product's promise (verified against Evidence) had no colour of its own.

## Decisions

- **One accent, and it means "you can act on this".** `--accent` fills the primary button and draws links, the focus ring, the active navigation item and the selected row. It is never decoration, and there is at most one filled accent button in a view.
- **Every other hue is a meaning, never drawn alone.** `--positive`, `--negative`, `--warning`, `--verified` and `--unverified` each come with a `-subtle` wash, and (all but positive) a `-border`. A pill, a toast or an error always shows an icon and a word with the colour (`components/ui/StatusPill`).
  - Verified and unverified now have their own hues. ADR-0017 kept verified as ink; that hid the product's signature.
  - Rule one of ADR-0017 ("`--tether` means provenance only") is retired. A citation is an interactive element and uses the accent like any other.
- **Semantic token names, in `frontend/app/globals.css`.** `--bg`, `--surface-1/2/3`, `--border-subtle/strong`, `--text-primary/secondary/tertiary`, the accent and the meanings above. Neutrals are slightly warm. **No pure black and no pure white**, in either theme.
  - The Monochrome Ledger names (`--ink`, `--leaf`, `--tether`, `--state-*` …) remain as aliases of the new tokens until the last screen moves off them, then are deleted.
- **One typeface for the interface.** Inter, with tabular numerals on every figure. IBM Plex Mono is for identifiers (CIN, ISIN, exchange codes) and code only. Labels are sentence case; the tracked uppercase eyebrow is gone.
  - The scale is 12, 13, 14, 16, 20, 24 and 32 px. Space stays on the 4 px grid. Radii are 4, 6 and 10 px. Borders separate surfaces; shadow sits only under floating ones. Motion is 120 to 200 ms ease-out and is switched off under `prefers-reduced-motion`.
- **New components are styled with Tailwind utilities that can only name a token.** The `@theme` block maps the tokens and switches off Tailwind's stock palette, type scale, radii and shadows.
  - `frontend/test/design-system.test.ts` rejects literal colours, raw font sizes, stock-palette classes and arbitrary values that carry a literal.
  - `frontend/test/contrast.test.ts` checks every text pair at 4.5:1 and every control boundary at 3:1 in both themes, asserts the two dark blocks are identical, and asserts no token is pure black or white.
- **Primitives live in `frontend/components/ui/`** and are shown, in both themes, at `/design-system` (development builds only; a production build answers 404).
  - Menus, popovers and tooltips are built on Radix, and the combobox on cmdk, for their keyboard and focus behaviour. Dialog and Sheet keep the existing tested overlay (`overlay.tsx`).
  - `DataTable` is the base of every list: sorting, column visibility remembered per table, columns that are empty on every row hidden by default, row actions, and `j`/`k`/arrows/Enter on rows.
- **Figures are printed one way** (`frontend/lib/format.ts`): ₹, Indian grouping, the unit always labelled, and a Fiscal year always spelled `FY2025-26`. The reader chooses crore, lakh or million and how negatives are shown (`frontend/lib/preferences.ts`); the choice changes how a number is printed, never the number.
- **Navigation is grouped, not counted.** Analyze (Companies, Research), Data (Schemas & Extraction, Audit log) and Configure (Prompts & models, admins only). The theme switch moves into the user menu. ADR-0017's "exactly four sections" test is replaced by one that asserts the groups. A Workspace remains a filter on Companies and never a gate (ADR-0014).

## Considered Options

- **Keep the monochrome palette and fix only contrast and type.** Rejected. Without a colour for interaction and one for verification, the two things an analyst most needs to see stay invisible.
- **A full component kit (shadcn's generator, or a styled library).** Rejected. It brings its own tokens and a stock palette; the primitives here are written against this system's tokens, and only the behaviour (Radix, cmdk) is borrowed.
- **CSS modules or the existing global stylesheet for new components.** Rejected for Tailwind utilities, which were already installed and unused. They remove the inline style objects every screen carried, and "tokens only" becomes checkable by a test.
- **Replace Dialog and Drawer with Radix as well.** Deferred. The existing overlay is tested and used by nine screens; nothing in the redesign needs behaviour it lacks.

## Consequences

- **Unmigrated screens change appearance at once**, because the old token names now resolve to the new palette and type. That is intended: the app stays coherent while screens move one phase at a time.
- **A screen that still uses a legacy class (`.btn`, `.input`, `.eyebrow`) must not mix it with utilities for the same property.** The global rules are unlayered and win over Tailwind's layered utilities.
- **Four runtime dependencies are added**: `radix-ui`, `cmdk`, `lucide-react` and `tailwind-merge`.
- **Text glyphs give way to icons** (`lucide-react`) as each screen moves; an icon-only button must carry a label (`IconButton` requires one).
