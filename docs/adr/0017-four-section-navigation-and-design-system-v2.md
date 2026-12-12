---
status: accepted
---

# Four-section navigation, and design system v2

> **Superseded in part by ADR-0028** (the palette, type, marks and the "exactly four sections" count). The redirects, the contrast test and "a state is never colour alone" still stand.

UX1 (#82, epic #90) restructures the frontend around what an analyst does, rather than around the screens S2–S10 added one at a time. It **supersedes the navigation parts of ADR-0014** ("Companies are the entry point; the document screens stay as operator views"). ADR-0014's decisions on live events over `fetch`, generated `/api/v1` types, the one Evidence panel and the narrow-screen tablist all stand.

## Decisions

- **The navigation has exactly four sections, and nothing else.**

  | Section | Route root | Replaces |
  |---|---|---|
  | Companies | `/companies` | Companies, Filings (`/documents`), Add a filing (`/ingest`) |
  | Research | `/research` | Research; an Agent run's view moves inline into the chat (#85) |
  | Schemas & Extraction | `/schemas` | Schema builder, Extraction schema (`/schema`), a Company's Extraction tab (#86, #87) |
  | Audit log | `/audit` | Agent activity (`/activity`), as a list of audit events (#88, #89) |

  - The "Operator views" group is gone. The list lives in `frontend/lib/navigation.ts`, which the rail, the breadcrumbs and their tests share.
  - **Quality and Costing have no UI.** The `/analytics` and `/costing` endpoints stay, because S10's spend caps read the same usage events. Only their screens, components and client helpers are removed.
  - **Old addresses redirect** (`next.config.ts`, temporary 307s, because the targets are still being redesigned): `/documents` and `/ingest` go to `/companies`, `/schema` to `/schemas`, `/activity` to `/audit`, and `/activity/:runId` to `/audit?run=:runId`. `/analytics` and `/costing` go to `/companies`, and `/documents/:id/costing` goes to the filing.
  - **`/documents/[docId]` stays.** Evidence for a Report not yet filed under a Company opens there.
  - **Nothing is stranded before its section is rebuilt.** Uploading is an "Add a filing" dialog on Companies, and `/audit?run=` still opens an Agent run, until #83 and #89 replace them.

- **The app shell.** It has a left rail, a breadcrumb bar and a content column.
  - **The rail** holds the four sections, a Workspace switcher (a filter on Companies, never a gate, as ADR-0014 said), a theme toggle and an account menu with Sign out.
  - **Collapsing.** The rail collapses to glyphs, and the labels stay as visually hidden text, so every link keeps its accessible name. A tablet (768–1023px) starts collapsed until the analyst chooses, and the choice is remembered. On a phone the rail becomes a scrolling top bar.
  - **The breadcrumb bar** names the section, the record (a Company by its name) and the page.
  - **The content column** may host a right-hand `Drawer`.

- **Design system v2 evolves Monochrome Ledger, and does not replace it.** It lives in `frontend/app/globals.css`, in token layers:
  - **Surfaces and elevation.** `--paper`/`--leaf`/`--leaf-2`/`--raised` (aliased as `--surface-0..3`), plus `--elev-0..3` and `--scrim`. Flat by default: shadow belongs only to floating surfaces.
  - **Ink and lines.** `--ink`, `--ink-soft`, `--ink-faint`, `--rule`, `--rule-soft`, and `--line-strong` for control boundaries. `--focus` is the focus ring.
  - **The ledger's marks.** `--tether`, `--tick` and `--flag` are unchanged.
  - **State.** `--state-{running,awaiting,failed,verified}-{fg,bg,line}`.
  - **Type.** The `--text-*` scale, plus `--leading-*` and `--weight-*`.
  - **Space and structure.** `--sp-*`, `--rail-w*`, `--chrome-h`, `--drawer-w`, `--page-body-h` and `--z-*`.
- **Rule one is unchanged: `--tether` means provenance only.** It is never a button, a link, an accent, or (new in v2) the focus ring. The focus ring was drawn with the tether until now and moves to `--focus`.
- **Rule two is new: hue is spent only on state, and never alone.**
  - Running and verified stay ink. Only the two states that ask the analyst to act carry a hue: awaiting approval (amber) and failed (red).
  - `components/ui/StatusMark` always draws a state with a glyph and a word as well, so it survives greyscale, colour blindness and a screen reader (WCAG 1.4.1).
  - A Claim's verification status keeps ADR-0014's ledger marks (tick, dotted flag, struck ink) in `components/research/StatusMark`. A run state is not a Claim status.
- **Contrast is a test, not a review step.** `frontend/test/contrast.test.ts` reads `globals.css` and checks both themes:
  - Every text pair must reach 4.5:1: ink, soft and faint ink on every surface, each state's foreground on its wash and on the sheets, and the primary button's label.
  - Every control boundary and ring must reach 3:1.
  - The dark theme is written once for the OS preference (`:root:not([data-theme="light"])`) and once for the toggle. The test asserts that the two blocks are identical.
- **Screens build on shared primitives** in `frontend/components/ui/`:
  - Button (and `buttonClass` for a `Link` that looks like one), Input and Field, Select.
  - Dialog and Drawer, which share the focus handling in `overlay.tsx`.
  - Tabs, and Table (sortable, sticky header).
  - EmptyState, StatusMark and Badge, Toast (with `ToastProvider` in `Providers`), Skeleton, and FileDrop.
  - The v1 `.btn` and `.input` classes stay, so screens not yet moved still match.

## Considered Options

- **A second accent hue for "interactive".** Rejected. It would compete with the tether and contradict the single-accent identity. Buttons are ink-filled or outlined.
- **Keeping every state monochrome.** This is ADR-0014's rule for Claim status. Rejected for run states: an approval waiting on the analyst, or a failed run, must interrupt a dense screen. Weight and underline alone did not do that. The hue is confined to those two states and always paired with a glyph and a word.
- **Redirects in each retired route file (`redirect()` in a page).** Rejected for `next.config` redirects. A config redirect answers before any page code loads, it maps `:runId` into a query string in one line, and the table is unit-tested.
- **`<dialog>` and `showModal()` for Dialog.** Rejected for now. jsdom does not implement `showModal`, so the tests could not exercise focus handling. The portal layer gives the same semantics (`role="dialog"`, `aria-modal`, Escape, focus return, focus trap when modal) and is tested.

## Consequences

- **#83–#89 redesign each section inside this shell**, on these tokens and primitives, and remove the stop-gaps: the Add-a-filing dialog, the `?run=` view on `/audit`, and the legacy `components/schema/` editor pieces, which nothing mounts now that `/schema` is gone.
- **A palette change that breaks AA contrast fails CI.** So does a dark theme that drifts between its two triggers.
- **The navigation tests assert the four sections by name and by order.** They also assert that no Quality, Costing or operator entry appears anywhere in the rail.
