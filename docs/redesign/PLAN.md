# FDI frontend redesign: plan

Status: **approved 2026-12-12; all seven phases built** (PR #159). Section 7 records where the build differs from this plan. This plan follows the findings in [AUDIT.md](AUDIT.md).

Phase 2 as built: below 1024px the sidebar stays an icon rail rather than becoming an overlay; the top-bar search opens the command palette (one search surface), and `/` focuses the page's own search field when it has one. Signed-in screens are photographed with `node scripts/shots/run.mjs`, which answers every API call from fixtures, so screenshots need no credentials.

Phase 1 as built differs from the text below in three ways:

- Button, Input, Select, Tabs, Dialog, Toast, Skeleton and EmptyState keep their existing implementations and were restyled through the stylesheet, so the 33 screens that use them changed with no code edits. The new primitives are written with Tailwind utilities.
- Radix is used for menus, popovers and tooltips only. Dialog and Sheet stay on the existing tested overlay.
- Screenshots cover `/design-system` and `/login`. Signed-in screens were not captured because no test credentials were provided.

## 1. Decisions needed before Phase 1

Each has a recommendation. Approving the plan as written accepts all of them.

| # | Decision | Recommendation | Why |
|---|---|---|---|
| 1 | The brief reverses ADR-0017's rules (no accent colour, provenance-only tether, exactly four nav sections) | Write ADR-0028 superseding the design-system and navigation parts of ADR-0017. Keep its redirects, its "contrast is a test" rule and its "state is never colour alone" rule | The current rules are enforced by tests; changing them silently would leave the ADRs wrong |
| 2 | Accent colour | A restrained indigo-blue (about `#4f6bed` on dark, `#3b55d9` on light), used for the primary button, focus ring, active nav, links and selection only | Reads as "interactive" without competing with green/red/amber, which are reserved for meaning |
| 3 | Typeface | Inter for the interface, with tabular figures on every number; IBM Plex Mono (already loaded) for CIN, ISIN, exchange codes and code | Inter has the ₹ glyph and good tabular numerals; keeping Plex Mono avoids one font download |
| 4 | Styling approach | Tailwind v4 utilities bound to the tokens for all new primitives and screens; remove `globals.css` sections and inline styles as each screen moves | Tailwind is already installed and nearly unused. It removes the 663 inline style objects and makes "tokens only" enforceable by lint |
| 5 | Workspace switcher | A persistent filter stored in the URL and `localStorage`, shown at the top of the sidebar; "All companies" is always an option | The backend has no workspace context, and ADR-0014 says a workspace is never an access gate |
| 6 | Company detail URLs | `/companies/[id]` becomes Overview; `/companies/[id]/reports` becomes the Reports tab; `?confirm=` on either still opens the confirmation; new `/companies/[id]/activity` | Every existing URL keeps working; only the default tab changes |
| 7 | Features the backend cannot serve yet | Build the client-side workaround listed in section 6 and leave the rest out, clearly absent rather than faked | Keeps the "no backend change" rule |
| 8 | Dead code (`ReportViewer`, `StageGraph`, `data/Value`, `lib/useJob`, unused client functions) | Delete in the final cleanup phase | No route reaches it, and it would otherwise need restyling |
| 9 | Where the work happens | A new worktree `D:/fdi-redesign` on branch `feat/ui-redesign` from `origin/main`, one commit per phase, one pull request per phase opened for review and never merged by me | Matches how the earlier epics were run; keeps this clone free for parallel sessions |
| 10 | Screenshots need a signed-in user | You provide `E2E_EMAIL` and `E2E_PASSWORD` for the local stack as environment variables, or tell me to read them from your env file | The Playwright helpers already expect these; I have not read any credentials |

## 2. Dependencies

| Package | Used for | Why it earns its place |
|---|---|---|
| `radix-ui` | Dialog, Sheet, Dropdown menu, Popover, Tooltip, Tabs, Select | Correct focus management, typeahead and arrow-key behaviour for menus and popovers, which the hand-written overlay does not have. Unstyled, so the tokens stay in charge |
| `cmdk` | Command palette and Combobox | The standard accessible palette; filtering, grouping and keyboard handling are done |
| `lucide-react` | Icons | Replaces Unicode glyphs, which render differently per platform and cannot be sized on the 4 px grid. Tree-shaken per icon |
| `tailwind-merge` | Merging utility classes in primitives | Small; needed once components accept a `className` |

Not added: a chart library (sparklines and small comparison bars are about 80 lines of SVG), a table library (the existing `Table` is extended), a date library (`Intl.RelativeTimeFormat` covers relative time), and shadcn's generator (the primitives are written against our tokens directly).

## 3. Phases

Each phase ends with: type check, lint, unit tests, `check:api`, a dev server, Playwright screenshots of the changed pages in both themes at 1280, 1440 and 1920 px (plus 1024 px for the shell), a written review against the brief, fixes, a commit and a short summary.

### Phase 1: design system

1. **Baseline.** Clean install in the worktree; confirm type check, lint and all 469 tests pass; capture "before" screenshots of every route in both themes.
2. **ADR-0028** as described in decision 1.
3. **Tokens** in `app/globals.css`, with the semantic names from the brief:
   - Colour: `--bg`, `--surface-1/2/3`, `--border-subtle/strong`, `--text-primary/secondary/tertiary`, `--accent` (with `-hover`, `-subtle`, `-fg`), `--positive`, `--negative`, `--warning`, `--verified`, `--unverified`, `--focus`, `--scrim`. Warm neutral greys; no pure black or white.
   - Type: 12, 13, 14, 16, 20, 24, 32 px; weights 400, 500, 600.
   - Space: the existing 4 px grid. Radius: 4, 6, 10 px. Elevation: borders first, two shadows for floating surfaces.
   - Motion: `--dur-fast` 120 ms, `--dur-base` 160 ms, `--dur-slow` 200 ms, ease-out; all disabled under `prefers-reduced-motion`.
   - The old names (`--ink`, `--leaf`, …) stay as aliases until the last screen moves, then go.
4. **Tests updated, not removed.** `contrast.test.ts` checks every new text pair at 4.5:1 and every boundary at 3:1 in both themes, and still asserts the two dark blocks match. `design-system.test.ts` keeps "no literal colours, no raw font sizes", adds "no arbitrary Tailwind values" and "no inline spacing literals", and drops the tether rule.
5. **Primitives** in `components/ui/`, each with tests for keyboard and ARIA behaviour: Button (four variants, three sizes, icon-only with required label), Input, Search, Select, Combobox, Tabs, Badge, StatusPill, Tooltip, DropdownMenu, Dialog, Sheet, Toast, Skeleton, EmptyState, ErrorState (with retry), DataTable, StatCard, Sparkline, Breadcrumbs, Kbd, CopyButton.
6. **DataTable**: sortable, sticky header, column visibility (saved per table), columns that are empty on every row hidden by default, row hover actions, `j`/`k`/arrows to move, `Enter` to open, skeleton rows while loading, empty and error slots.
7. **Number formatting** in `lib/format.ts`: `formatMoney(value, unit, { scale, negatives })` with ₹, Crore/Lakh/Million, parentheses or red negatives, an always-visible unit label, and one `formatFiscalYear` ("FY2025-26"). The setting lives in a small preferences store (`localStorage`), exposed in the user menu and on financial tables.
8. **`/design-system`**: every token and component in both themes side by side. Returns 404 in production builds.

### Phase 2: app shell

- **Sidebar**: collapsible between a 56 px icon rail and about 240 px. Workspace switcher at the top. Groups: *Analyze* (Companies, Research), *Data* (Schemas & Extraction, Audit log), *Configure* (Prompts & models, admins only; the group is hidden otherwise). User menu at the bottom: avatar, name, theme, number format, sign out. A pre-paint script applies the saved collapse state.
- **Top bar**: breadcrumbs that resolve record names (Companies › Tata Consultancy Services › FY2025-26), global search, and a ⌘K hint.
- **Command palette** (`⌘K` / `Ctrl+K`): jump to any Company, report or conversation; start new research; switch theme; go to any section. It queries the existing list endpoints.
- **Keyboard**: `/` focuses search, `N` starts new research, `j`/`k`/`Enter` in tables, `Esc` closes panels, `?` opens a shortcut list. Shortcuts appear in tooltips and are ignored while typing in a field.
- **Route states**: `error.tsx` with retry, `not-found.tsx`, and skeleton `loading.tsx` per section.
- **Responsive**: the sidebar collapses to the rail below 1280 px and to an overlay below 1024 px.
- `lib/navigation.ts` stays the single source for nav, breadcrumbs and the palette; its tests are rewritten for the three groups.

### Phase 3: Companies list

- Header with title, one-line description and "Add company". Summary strip: Companies, total filings, awaiting confirmation, last activity.
- Search synced to `?q=`; filter chips for sector, latest FY, extraction status and workspace, synced to the URL.
- Columns: Company (name, with ticker and exchange beneath), CIN (mono, copy on hover), Sector, Filings, Latest FY, Extraction status, Last activity (relative, exact date in a tooltip). Workspace membership moves into the row menu and the preview.
- Row actions: Open, Research this company, Upload filing.
- Preview sheet on row click: identifiers, key facts, filings by year with status, latest figures, "Open company". `Enter` on a focused row opens the Company page.
- The "awaiting confirmation" notice becomes a compact banner with a count and a review action.

### Phase 4: Company detail

- Header: name, ticker, CIN and ISIN (copyable), sector, workspaces; actions Research, Upload report, Edit.
- **Overview**: stat cards for revenue, EBITDA (if available), PAT and margins, each with year-on-year change and a sparkline; latest reports; recent research.
- **Reports**: by fiscal year, with status, pages, ingestion progress and "Open in viewer". Upload and confirmation flows keep their behaviour.
- **Financials**: a statement table that opens populated with the key concepts, FY columns, consolidated/standalone switch, units toggle. Every figure opens its Evidence in a side sheet. The metric workbench stays, restyled, below it. Accepts `?concept=` so answers can link to it.
- **Research**: conversations scoped to this Company, with "New research".
- **Activity**: the Company's change feed.
- The report viewer (`FogViewer`) gets the new shell, toolbar and panel styling; its behaviour is unchanged.

### Phase 5: Research

- **Three panes**: conversation list | thread | Evidence. The Evidence pane is collapsible and shows a short explainer when nothing is selected, so its place is always visible.
- **Conversation list**: Today / Last 7 days / Older; two-line titles with a tooltip, Company chips and relative time; search, rename, pin and delete.
- **New state**: a centred composer with the scope picker as a visible control (All companies, chosen Companies, fiscal years, basis) and suggested prompts as cards that set scope and text.
- **Thread**: the user message, then the plan as collapsible steps with live status (the existing activity data), then the answer.
- **Answers**: figures become citation chips (`₹2,55,324 Cr [1]`) that open the Evidence pane at the document, page and highlighted region. Verified figures carry a check. "Could not verify" is its own section with reasons. The verified-claims list is open by default. Where an answer has comparable figure claims across Companies or years, a small table is rendered above the prose.
- **Unchanged rule**: streamed text shows no verification marks until the stored answer arrives (ADR-0012, ADR-0019).
- **Answer actions**: copy, export as Markdown or CSV, open in Financials, regenerate (asks again), open as research report.
- **Composer**: sticky, scope chip, Enter to send, Shift+Enter for a new line, stop while running.
- **Evidence pane**: document, fiscal year, basis and page in a header; the quoted passage; compact page controls; "Open report".
- `/research/sessions/[id]` gets the same shell and panes.

### Phase 6: Schemas & Extraction, Audit log, Prompts & models

- **Schemas**: DataTable list; the editor, versions and extraction tabs restyled on the new primitives.
- **Extraction**: run list with progress bars; a failed run expands to a readable error with **Retry** (the endpoint exists; only a client function is added); results and compare in side sheets.
- **Audit log**: filter bar with chips, a timeline grouped by day (actor, action, entity, time), and the existing detail and diff in a side sheet. All nine query params keep working.
- **Prompts & models**: list on the left, editor on the right, with tabs for Prompt, Model, Evaluate and History. The model test call becomes the "Test" panel.
- **Login**: restyled to match.

### Phase 7: cleanup

- Remove the token aliases, the old `globals.css` sections, the dead code from decision 8, and the old fonts.
- Update `frontend/README.md`, `docs/technical` and the three Playwright workflows.
- Full accessibility pass: keyboard-only walk of every route, axe checks in both themes, focus order, reduced motion.

## 4. What stays fixed

- No backend, API, data model or auth change. `lib/api/v1.d.ts` and the OpenAPI snapshot are not edited.
- Every route, query param and redirect in AUDIT.md section 3 keeps working. A test asserts the route and param list.
- React Query keys, polling intervals and the event-stream client are untouched.
- Domain vocabulary from `CONTEXT.md` (Company, Report, Fiscal year, Evidence, Claim) is kept in the interface.
- No test is deleted to make a phase pass; selectors and labels are updated with the screen they cover.

## 5. Risks

| Risk | Mitigation |
|---|---|
| Thirty test files select by text that will change | Update tests in the same commit as each screen; primitives keep their accessible roles so most queries survive |
| Old and new styles coexist for several phases | Token aliases keep unmigrated screens coherent; the shell moves first so every page shares one frame |
| Per-row lookups on the Companies list (identifiers, report status) | Fetched lazily for visible rows only, cached for five minutes, and listed as a backend ask |
| Radix and `cmdk` under React 19 and jsdom | Verified in Phase 1 with primitive tests before any screen depends on them |
| Parallel sessions editing the same frontend files | Separate worktree and branch; rebase on `origin/main` at the start of every phase |
| Comparison tables built from claims could misstate a figure | Rendered only from verified figure claims with matching concept and unit; otherwise the prose stands alone |

## 6. Backend asks

None of these is built in this redesign. Each row says what the interface does in the meantime.

| # | Ask | Needed for | Until then |
|---|---|---|---|
| 1 | Identifiers (NSE, BSE, ISIN) on `CompanySummaryOut` | Ticker and exchange on the list | Lazy per-row call to `/companies/{id}/identifiers` |
| 2 | An extraction status and pending/failed counts on `CompanySummaryOut` | Status pill, status filter, "pending extraction" in the summary strip | Status derived from a lazy per-row reports call; the filter and the pending count cover only rows checked so far and say so |
| 3 | Workspace ids on `CompanySummaryOut` | Workspace filter chip without extra calls | One call per workspace |
| 4 | `pinned` on conversations | Pin that follows the user across devices | Pins stored in `localStorage` |
| 5 | Readable auto-titles, and a flag for system-created conversations | Clean history; hiding simulation runs | Titles shown as stored, with Company chips and time for context |
| 6 | Report-level scope on a message | "Pick specific reports" in the scope picker | Scope by Company, fiscal year and basis only |
| 7 | Answer feedback endpoint | Thumbs up and down | Feedback control left out |
| 8 | Regenerate endpoint that replaces an answer | True regenerate | "Regenerate" asks the same question again as a new turn |
| 9 | EBITDA as a value in financial history, if the live check shows it is missing | EBITDA stat card | Card shows EBITDA margin, or is omitted |
| 10 | Extraction-schema coverage per report | "Extraction coverage %" on the Reports tab | Ingestion progress shown instead |
| 11 | Prompt test endpoint (run a draft against sample input) | Prompt "Test" panel | Model test call and the eval run |
| 12 | Numeric value and unit on figure claims | Crore/Lakh/Million toggle inside answers | Claims shown as printed, unit labelled; the toggle applies to Financials and Overview |
| 13 | A unified search endpoint | Faster command palette | The palette queries Companies and conversations separately |
| 14 | Name and email of the signed-in user (the client keeps only a token today) | Avatar initials and name in the user menu | A generic avatar labelled "Account" |
| 15 | Structured before/after on audit events | Uniform diff view | The existing client-side derivation |
| 16 | Server-side sort, filter and paging for Companies | Lists beyond a few hundred rows | Client-side over the full list |
| 17 | Headline figures per Company on the list, or a light summary endpoint | Latest figures in the Companies preview | The preview makes one or two `financial-history` calls |
| 18 | A Company activity feed covering every actor | The Activity tab for non-admins | Audit events filtered by Company (non-admins see only their own) beside "Record changes" |
| 19 | Rupee-normalised metric inputs and restatement differences as values | Units toggle in the metric workbench; "restated by" amounts | Inputs shown as printed; "Restated" discloses the first-printed value |
| 20 | Fiscal-year and basis scope persisted on a conversation | Scope that survives reloads and devices | Kept per browser session and sent as message context |
| 21 | Filing names, and stage-level progress and errors, on extraction runs | Run progress by stage; failures named by filing | Progress by filings done; names borrowed from the results call |
| 22 | Diff between any two prompt versions | Comparing history entries | Only draft against live is diffed |
| 23 | Schema name on extraction-run audit events | Readable audit rows | The schema id is shown |
| 24 | A users endpoint | The audit log's user filter | Lists only users seen in loaded pages |

## 7. As built

Where the build differs from sections 3 and 6. Screenshots of every screen, in both themes, are in [screenshots/](screenshots/).

- **Shell**: below 1024 px the sidebar stays a 56 px rail rather than an overlay. The top-bar search is the command palette itself, not a second field.
- **Companies list**: a click or Space opens the preview; Enter opens the Company. "New workspace" was added to the Workspace chip (the old page had no way to create one). CIN starts hidden below 1280 px so the table fits at 1024. Filters are single-select.
- **Company detail**: the header action is "New research", so it does not clash with the Research tab. Evidence opens in a non-modal sheet. EBITDA shows as a margin, from the backend metric (ask 9). Overview cards sit 2 × 2 below the `2xl` breakpoint.
- **Research**: pins live in `localStorage` (ask 4). Fiscal-year and basis scope are per browser session (ask 20). "Ask again" re-sends the question (ask 8). No feedback control (ask 7). The comparison table renders below the answer text, not above it.
- **Schemas & Extraction**: results and run compare stay inline (the Fields × filings grid needs the width); only Evidence moved to a sheet. Run progress counts filings, not stages (ask 21). The prompt Test tab is the existing evaluation run; the model test call stays beside the deployment field (ask 11).
- **Audit log**: a day-grouped list, not a `DataTable`, so it has no `j`/`k` navigation.
- **Cleanup**: dead modules and about 770 lines of unused CSS are gone. The report viewer accepts `?page=N`, so Evidence's "Open report" lands on the cited page. `frontend/README.md` is left to the docs-refresh branch, which rewrites it. The three Playwright workflows have updated selectors but were not run (they need a live backend).
- **Still on legacy styling**: `components/activity/RunDetail.tsx` (inside the audit detail sheet), `components/reports/ResearchReports.tsx`, `research/Timeline.tsx`, the `RefMark` page chips, the `.input`, `.eyebrow` and `.ledger-table` classes a few screens still use, and the `Sheet` close glyph.
