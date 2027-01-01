# frontend

The web app for Financial Document Intelligence. It runs on Next.js 16 (App Router), React 19, TypeScript, Tailwind CSS 4 and TanStack Query 5, and uses pdf.js to show the source page behind every figure. Menus, popovers and tooltips are built on Radix, the command palette and combobox on cmdk, and icons come from lucide-react.

The full code-level reference is [`docs/technical/06-frontend.md`](../docs/technical/06-frontend.md). The design system is decided in [ADR-0028](../docs/adr/0028-quiet-precision-design-system-and-grouped-navigation.md); the redesign that introduced it is recorded in [`docs/redesign/`](../docs/redesign/PLAN.md). For running the whole stack, see the [root README](../README.md).

## Screens

The sidebar groups the screens by what the analyst is doing (ADR-0028, `lib/navigation.ts`):

| Group | Section | Route | What it's for |
|---|---|---|---|
| Analyze | **Companies** | `/companies` | Every Company in one table, with a summary strip (Companies, filings, pending extraction, last activity), search across name, alias, ticker and CIN, and filter chips for sector, latest Fiscal year, extraction status and Workspace. Search, filters and the open preview live in the URL (`?q=`, `?sector=`, `?fy=`, `?status=`, `?workspace=`, `?preview=`). A click or Space opens a preview sheet; Enter opens the Company. Reports awaiting confirmation show as a banner. |
| | | `/companies/[id]` | A Company's header (name, exchange codes, CIN, ISIN, sector, Workspaces; New research, Upload report, Edit) and five tabs:<br>• *Overview* (`/companies/[id]`): headline figures with year-on-year change and a sparkline, latest Reports, recent research.<br>• *Reports* (`/reports`): Reports by Fiscal year with what happens to each in plain words, and Retry, which shows its cost first; upload and confirmation. `/reports/[docId]` opens one in the report viewer.<br>• *Financials* (`/financials`): a statement table by Fiscal year on the chosen basis and units; every figure opens its Evidence in a side sheet; restatements marked; the Metric calculator below. `?concept=` selects a row.<br>• *Research* (`/research`): that Company's Conversations.<br>• *Activity* (`/activity`): the Company's Audit events and record changes. |
| | **Research** | `/research`, `/research/[conversationId]`, `/research/sessions/[id]` | Three panes: the Conversation list (pinned, Today, Last 7 days, Older), the thread with the composer under it, and a collapsible Evidence pane. A new Conversation starts from a composer with a scope picker (Companies, Fiscal years, basis) and suggested prompts; `?company=` pre-scopes it. Answers carry citation chips, a verified-Claims list and a separate "could not verify" section; actions are Copy, Export (Markdown, or verified figures as CSV), Open in Financials, Ask again and Open as research report. |
| Data | **Schemas & Extraction** | `/schemas`, `/schemas/[id]` | The FDI system schema (read-only) and user schemas, with Fork. Each schema has three tabs (`?tab=`):<br>• *Editor*: change the draft.<br>• *Versions*: history with change notes.<br>• *Extraction*: run it across Reports, including draft dry runs; retry failed filings; review values; compare runs; export CSV or XLSX. |
| | **Audit log** | `/audit`, `/audit?run=<id>` | Who did what, and when, grouped by day. Filters and the open event live in the URL; the event or Agent run opens in a side sheet. |
| Configure (admins only) | **Prompts & models** | `/prompts` | The LLM registry: the live prompt and model for each Operation (`?op=`), with tabs for Prompt, Model, Test (the eval and approval gate) and History (with rollback). |
| | **Processing** | `/processing`, `/processing/[batchId]` | Batches: many Reports processed together under one spending limit. Make a draft, fill it with PDFs and Reports FDI holds, start, pause and resume it, raise its limit, and see what became of each Report. The tab Stopped steps (`?tab=stopped`) lists what stopped with its technical reason and Retry, and the services Reports need. |

- `/login` is the only public page. There is no sign-up: accounts are created with `fdi-admin` (see the root README).
- `/design-system` shows every token and primitive in both themes. It exists in development only; a production build answers 404.
- `/documents/[docId]` opens a Report that is not filed under a Company; a filed one redirects to its Company.
- Routes from older versions of the app redirect to their new place (`next.config.ts`). `/companies/[id]/extraction` forwards to the schema's Extraction tab, and `/companies/[id]/research-reports` still answers at its address but is no longer a tab.
- A settled Report is not asked about again, so one that someone else retries shows that only when the window is focused again or the page is opened anew.
- There is no Quality or Costing screen.

## Shell

Every signed-in page sits in the app shell (`components/shell/AppShell.tsx`):

- **Sidebar**: the Workspace switcher, the grouped navigation, and the account menu (theme, how figures are shown — crore, lakh or million — keyboard shortcuts, sign out). It collapses to a 56 px icon rail, and starts collapsed below 1280 px until the user chooses.
- **Top bar**: breadcrumbs that resolve Company and Schema names, and a search button that opens the command palette.
- **Command palette** (`Ctrl+K` / `⌘K`, `components/shell/CommandPalette.tsx`): jump to any Company, Conversation, Report or section, start new research, switch theme, toggle the sidebar.
- **Keyboard shortcuts** (`lib/shortcuts.ts`): `/` focuses the page's search, `N` starts new research, `[` toggles the sidebar, `?` lists every shortcut, `Esc` closes a panel. In tables, `J`/`K` move between rows and Enter opens one. Shortcuts are ignored while typing in a field.

`AuthGate` wraps the shell. `/login` and `/design-system` render without it.

## How it talks to the API

- **Base URL:** `NEXT_PUBLIC_API_URL`, default `http://localhost:8000` (`lib/apiBase.ts`). In production it is `/api`, same-origin behind Caddy.
- **Auth** (`lib/auth.ts`, ADR-0002):
  - The ~15-minute access token is kept **only in memory**.
  - The refresh token is an httpOnly cookie. On reload, `restoreSession` trades it for a new access token.
  - `authorizedFetch` attaches the bearer token and refreshes once on a 401.
- **Live updates** (`lib/sse.ts`, ADR-0014):
  - Server-sent events are read over `fetch`, not `EventSource`, because `EventSource` cannot send an `Authorization` header.
  - On reconnect the client resumes with `Last-Event-ID`. If streaming keeps failing, it falls back to polling.
  - The chat shows only answer text that has passed the answer policy (`lib/answerStream.ts`, ADR-0019).
  - Agent activity is a pure fold over the run's events (`lib/activity.ts`, ADR-0021).
- **Typed API:** the `/api/v1` types (`lib/api/v1.d.ts`) are generated from the committed OpenAPI snapshot `lib/api/v1-openapi.json`.
  - After a backend change, regenerate the snapshot (see [`backend/README.md`](../backend/README.md#openapi)), then run `pnpm gen:api`.
  - `pnpm check:api` fails in CI if the types are stale.

## Design system

The design system is **quiet precision** (ADR-0028, which supersedes the palette, type and navigation parts of ADR-0017). Its tokens live in `app/globals.css`; the `@theme` block maps them to Tailwind utilities and switches off Tailwind's stock palette, type scale, radii and shadows.

The rules:
1. **One accent, and it means "you can act on this":** the primary button, links, the focus ring, the active navigation item and the selected row. Nothing else.
2. **Every other hue is a meaning** (positive, negative, warning, verified, unverified) and is never drawn alone: a pill, toast or error always shows an icon and a word with the colour (`components/ui/StatusPill.tsx`).
3. **No pure black and no pure white**, in either theme.
4. **Tokens only.** Components use Tailwind utilities that name a token; no literal colours, raw font sizes, stock palette classes or arbitrary values carrying a literal.

Type is Inter, with tabular numerals on figures; IBM Plex Mono is for identifiers (CIN, ISIN, exchange codes) and code. Figures are printed by `lib/format.ts`: ₹, Indian grouping, the unit always labelled, and Fiscal years as `FY2025-26`. The reader's choice of crore, lakh or million (`lib/preferences.ts`) changes how a number is printed, never the number.

Rules 3 and 4, and contrast, are tests: `test/design-system.test.ts` scans `app/` and `components/`, and `test/contrast.test.ts` checks every text pair at 4.5:1 and every control boundary at 3:1 in both themes.

The Monochrome Ledger token names (`--ink`, `--leaf`, `--tether`, `--state-*`, …) remain in `globals.css` as aliases of the new tokens for the few components still on legacy styling (listed in [`docs/redesign/PLAN.md`](../docs/redesign/PLAN.md#7-as-built)). Don't use them in new code. `extend-DESIGN.md` is an external reference from the earlier monochrome design; it is not FDI's spec.

## Components

`components/` is grouped by area:

- `ui/`: the primitives (`Button`, `Input`, `Search`, `Select`, `Combobox`, `Tabs`, `Menu`, `Popover`, `Tooltip`, `Dialog`, `Sheet`, `Drawer`, `Toast`, `DataTable`, `StatCard`, `Sparkline`, `StatusPill`, `Skeleton`, `EmptyState`, `Kbd`, `CopyButton` and others), exported from `components/ui/index.ts` and shown at `/design-system`. Build screens on these. `DataTable` is the base for lists: sorting, remembered column visibility, row actions and keyboard row navigation.
- `shell/`: `AppShell`, `Sidebar`, `TopBar`, `Breadcrumbs`, `CommandPalette`, `ShortcutsDialog`, `AuthGate`.
- One folder per area: `companies/` (with `companies/list/` for the Companies list), `processing/` (what happens to a Report, Retry, Batches and stopped steps), `research/` (with `research/chat/`), `evidence/`, `fog/` (the report viewer), `viewer/`, `schemas/`, `extraction/`, `audit/`, `activity/`, `prompts/`, `reports/`, `data/`, `design-system/`.

## Develop

The project uses **pnpm 9 through corepack** and Node 24. Ignore the stray `package-lock.json`.

```powershell
corepack enable
pnpm install
pnpm dev            # http://localhost:3000, expects the API at NEXT_PUBLIC_API_URL
```

To use a different API port, for example a local Compose override that maps the API to 9514, set the variable first:

```powershell
$env:NEXT_PUBLIC_API_URL="http://localhost:9514"; pnpm dev
```

Or run the frontend inside the stack with `--profile ui` (see the root README).

## Scripts

| Script | Does |
|---|---|
| `pnpm dev` / `build` / `start` | Next.js dev server / production build / serve the build |
| `pnpm lint` | ESLint |
| `pnpm typecheck` | `tsc --noEmit` |
| `pnpm test` | Vitest (jsdom, Testing Library, msw). Tests sit next to the code as `*.test.ts(x)`; guard tests are in `test/`. In CI: `pnpm exec vitest run`. |
| `pnpm gen:api` | regenerate `lib/api/v1.d.ts` from the snapshot |
| `pnpm check:api` | fail if `v1.d.ts` is out of date with the snapshot |
| `pnpm e2e` | Playwright workflows in `e2e/` (extraction, investigation, comparison, report processing, Batches) |

CI runs lint, typecheck, `check:api`, vitest and build.

The Playwright e2e suite is opt-in and not run in CI:
- It skips unless `E2E_BASE_URL`, `E2E_EMAIL` and `E2E_PASSWORD` are set.
- It needs the full stack running.
- It makes real Azure calls, so it spends money.

`report-processing` and `batch` are the exceptions: they run against the backend's processing harness, whose Azure is a fake. Start that first (needs Docker), then the web app with the address it prints:

```powershell
cd backend; uv run python -m tests.harness.processing.serve           # prints the three values below
$env:NEXT_PUBLIC_API_URL="http://localhost:<port>"; pnpm dev --port 3100   # in frontend/
$env:E2E_BASE_URL="http://localhost:3100"; $env:E2E_EMAIL="..."; $env:E2E_PASSWORD="..."
pnpm e2e report-processing                                            # a fresh harness for each run
```

`batch` is run the same way, with `serve --admin` and `pnpm e2e batch`: only an admin has Batches.

It is for short tests only: its password is fixed, and the fake Azure listens on every interface.

With `E2E_MOCK_API=1` and only `E2E_BASE_URL` both run against made-up answers, without a backend. `PW_CHANNEL=msedge` uses the installed Edge.

### Screenshots and accessibility checks

`scripts/shots/run.mjs` drives the signed-in app without a backend: every API call is answered from the fixtures in `scripts/shots/`, so no credentials are needed. It needs a running dev server (`BASE`, default `http://localhost:3100`) and a Chromium; by default it uses the installed Edge (`PW_CHANNEL=msedge`).

```powershell
pnpm dev --port 3100                                   # in one terminal
node scripts/shots/run.mjs shots-out [name-filter]     # screenshots
$env:AXE="1"; node scripts/shots/run.mjs shots-out     # axe-core (WCAG 2 A/AA) on every screen instead
```

With `AXE=1` it exits non-zero if any screen has a violation. axe-core is not a direct dependency; the script finds it in the pnpm store. Neither run is part of CI.
