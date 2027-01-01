# 06 · Frontend Reference — Screens, Shell, Data Layer, Design System

> Part of the FDI technical documentation set ([index](README.md)). Refreshed 2026-12-12
> against `main`, after the "quiet precision" redesign (PR #159). The UI is a Next.js App
> Router client app in `frontend/`. Its screens are grouped in a sidebar as Analyze, Data
> and (admins only) Configure (ADR-0014, ADR-0017, ADR-0028).

---

## 1. Stack at a glance

| Layer | Technology |
|---|---|
| Framework | Next.js 16.2.10 (App Router). Route pages are client components (`"use client"`); `next.config.ts` sets `output: "standalone"` and the legacy redirects (§2.4) |
| UI runtime | React 19.2.4 / react-dom 19.2.4 |
| Server state | TanStack Query 5 (the only data layer) |
| PDF | pdfjs-dist 4, drawn directly on a canvas so provenance boxes share its coordinate space |
| Styling | Tailwind 4 utilities bound to the CSS custom-property tokens in `app/globals.css` (§7); `clsx` + `tailwind-merge` behind `components/ui/cn.ts` |
| Behaviour primitives | `radix-ui` (menus, popovers, tooltips), `cmdk` (command palette, combobox) |
| Icons | `lucide-react` |
| Language | TypeScript 5, `strict`, alias `@/* → ./*` |
| API types | `openapi-typescript` 7.13.0 generates `lib/api/v1.d.ts` from the committed `lib/api/v1-openapi.json` |
| Unit tests | Vitest 3 + Testing Library + MSW 2, jsdom |
| Browser tests | Playwright 1.65.1 (opt-in, `frontend/e2e/`); the same library drives the screenshot and axe script (§8.3) |
| Package manager | pnpm 9.15.9 via corepack (`packageManager` pin). `package-lock.json` is a stray file; `pnpm-lock.yaml` is the lockfile CI installs from |
| Runtime | Node 24 (CI and both frontend images) |
| Fonts | `next/font/google`: Inter (the interface, tabular numerals on figures) and IBM Plex Mono 400/500 (identifiers and code only) |

Scripts (`frontend/package.json`):

| Script | What it does |
|---|---|
| `pnpm dev` / `build` / `start` | Next.js dev server, production build, production server |
| `pnpm lint` | ESLint (flat config, `eslint-config-next`) |
| `pnpm typecheck` | `tsc --noEmit` |
| `pnpm test` | Vitest (watch mode; CI uses `pnpm exec vitest run`) |
| `pnpm gen:api` | Regenerate `lib/api/v1.d.ts` from `lib/api/v1-openapi.json` |
| `pnpm check:api` | `scripts/check-api-types.mjs`: fails if `v1.d.ts` is not what `gen:api` would write |
| `pnpm e2e` | Playwright against a running stack |

API base URL: `lib/apiBase.ts` reads `NEXT_PUBLIC_API_URL`, default
`http://localhost:8000`. It is inlined at build/dev start, so changing it needs a restart.
In the dev compose the browser calls the API cross-origin (backend CORS allowlist
`FDI_CORS_ORIGINS`, default `["http://localhost:3000"]`). The production image is built
with `NEXT_PUBLIC_API_URL=/api` and served same-origin behind Caddy.

Docker: `docker/frontend.Dockerfile` runs `pnpm dev` (the `frontend` service, profile
`ui`, in `docker/compose.yml`); `docker/frontend.prod.Dockerfile` builds the standalone
output and runs `node server.js` (used by `docker/compose.prod.yml` and the CI image
build).

---

## 2. Routes

### 2.1 Sections

`lib/navigation.ts` is the one list the sidebar, command palette and breadcrumbs share:
`SECTIONS` (what every analyst sees), `ADMIN_SECTIONS`, and `NAV_GROUPS`, which groups them.

| Group | Section | Routes | Main component |
|---|---|---|---|
| Analyze | **Companies** | `/companies` — summary strip (Companies, filings, pending extraction, last activity), awaiting-confirmation banner, search and filter chips, the Companies table, a preview sheet; **Add company**, **New workspace** (§3.1) | `app/companies/page.tsx`, `components/companies/list/` |
| | | `/companies/[companyId]` and its tabs (§2.2) | `components/companies/CompanyShell.tsx` |
| | | `/companies/[companyId]/reports/[docId]` — one Report in the provenance viewer; `?page=N` opens that page. The Company frame steps aside here | `components/fog/FogViewer.tsx` |
| | **Research** | `/research` — new Conversation (`?company=` pre-scopes it); `/research/[conversationId]` — an existing one (§3.2) | `components/research/chat/ResearchChat.tsx` |
| | | `/research/sessions/[sessionId]` — a saved Research session (Findings, Claims, saved Metric and comparison results, Research reports) | `components/research/ResearchSessionView.tsx` |
| Data | **Schemas & Extraction** | `/schemas` — all Extraction schemas in a `DataTable`, system schemas first; **New schema**, **Fork** | `components/schemas/SchemaList.tsx` |
| | | `/schemas/[schemaId]` — tabs **Editor** (draft: Save, Validate, Publish with a change note, Discard), **Versions**, **Extraction** (run a version or the draft as a dry run, retry failed filings, review values, compare runs, export). The tab is `?tab=`; `?company=` narrows Extraction to one Company | `components/schemas/SchemaWorkspace.tsx`, `ExtractionTab.tsx` |
| | **Audit log** | `/audit` — Audit events grouped by day; filters, `?event=` and `?run=` in the URL; the event (or Agent run) opens in a side sheet; CSV export; "Load more" | `components/audit/AuditLog.tsx`, `AuditEventDetail.tsx`, `components/activity/RunDetail.tsx` |
| Configure (admins only) | **Prompts & models** | `/prompts` — every LLM Operation with its live prompt and model and pending drafts. `?op=` selects one: the list narrows to the left and the editor opens beside it with tabs (`?tab=`) Prompt, Model, Test (the draft's eval run and approval; absent in prod) and History (with rollback) | `components/prompts/` |
| | **Processing** | `/processing` — tab Batches: every Batch with its state, money and counts; "New Batch" makes a draft. `?tab=stopped`: every stopped step with its technical reason and Retry, and the services. `/processing/:batchId` — one Batch: fill the draft, Start, Pause, Resume, the spending limit, its Reports | `components/processing/` |

Other routes:

- `/login` — email + password form. No sign-up or reset link; accounts come from
  `fdi-admin` (see [07](07-setup-and-operations.md)).
- `/` — redirects to `/companies`.
- `/documents/[docId]` — a Report outside a Company. It redirects to the Report's Company
  page when it is filed under one (keeping `?page=`); otherwise it renders `FogViewer` here.
- `/design-system` — every token and primitive in both themes
  (`components/design-system/Showcase.tsx`). Development only: a production build answers
  404. It renders without the shell and needs no session.
- `app/error.tsx` (error with retry, inside the shell), `app/not-found.tsx` and
  `app/loading.tsx` (a skeleton page) are the route-level states.

### 2.2 A Company

`CompanyShell` draws the header — name, exchange codes (NSE, BSE), CIN and ISIN (each
copyable), sector, Workspaces, aliases; actions **New research**, **Upload report** and a
menu with **Edit company** and **Extraction results** — and five tabs (`COMPANY_TABS`):

| Tab | Route | Component |
|---|---|---|
| Overview | `/companies/[companyId]` — headline figures (revenue, PAT, EBITDA margin, PAT margin) with Fiscal year, year-on-year change, sparkline and source; latest Reports; recent research. `?confirm=<doc>` forwards to the Reports tab | `CompanyOverview.tsx` |
| Reports | `/companies/[companyId]/reports` — Reports by Fiscal year with type, bases, what happens to each (with Retry) and page count; open, upload a new version, delete. `?confirm=<doc>` opens that Report's confirmation | `CompanyFilings.tsx`, `AddFilingDrawer.tsx`, `ConfirmLink.tsx` |
| Financials | `/companies/[companyId]/financials` — a statement table, Concepts down the side and Fiscal years across, on the chosen basis and units; each figure opens its Evidence in a non-modal side sheet; restated figures keep the first-printed value one click away; `?concept=` selects a row. The Metric calculator sits below | `FinancialHistory.tsx`, `EvidenceSheet.tsx`, `MetricWorkbench.tsx` |
| Research | `/companies/[companyId]/research` — the user's Conversations whose scope includes this Company, each opening in Research. An old `?conversation=` link forwards to `/research/[id]` | `CompanyResearch.tsx` |
| Activity | `/companies/[companyId]/activity` — the Audit log narrowed to this Company, beside the Company's own change record (`/companies/{id}/changes`) | `CompanyActivity.tsx` |

Two more addresses answer under a Company but are not tabs:
`/companies/[companyId]/research-reports` (`components/reports/ResearchReports.tsx`; the
Research tab is highlighted there) and `/companies/[companyId]/extraction`, which forwards
to the schema's Extraction tab narrowed to the Company (`ExtractionRedirect`).

### 2.3 Layout and providers

- `app/layout.tsx` loads Inter and IBM Plex Mono as CSS variables and runs an inline
  script that sets `data-theme` (from `localStorage["fdi-theme"]`) and `data-rail` (from
  `localStorage["fdi-rail"]`) on `<html>` before first paint. It wraps the app in
  `Providers` and `AuthGate`.
- `app/providers.tsx`: `QueryClientProvider` (`staleTime` 5 s; `retryUnlessAnswered` never
  retries a 4xx `ApiError` and retries 5xx/network failures once) and `ToastProvider`.
- `components/shell/AuthGate.tsx`: client-side login wall around `AppShell`. `/login` and
  `/design-system` render bare; everything else restores the session and otherwise sends
  the user to `/login` with a return address. The API is the real gate — every route
  except auth and health returns 401 without a bearer token.

### 2.4 Legacy redirects (`next.config.ts`)

All temporary (307):

| From | To |
|---|---|
| `/documents`, `/ingest`, `/analytics`, `/costing` | `/companies` |
| `/schema` | `/schemas` |
| `/activity` | `/audit` |
| `/activity/:runId` | `/audit?run=:runId` |
| `/documents/:docId/costing` | `/documents/:docId` |

There is no Quality or Costing screen any more. The backend `/analytics`, `/costing` and
`/documents/{id}/cost` endpoints still exist (spend caps read the same usage events).

---

## 3. The shell and the main screens

`components/shell/AppShell.tsx` frames every signed-in page: a skip link, the sidebar, the
top bar, the command palette and the shortcuts dialog.

- **Sidebar** (`Sidebar.tsx`): the Workspace switcher at the top (a Workspace is a filter
  on Companies, never a gate — ADR-0014; the choice is `?workspace=` and is remembered by
  `lib/workspace.ts`), the grouped navigation (Analyze, Data, and Configure for admins,
  via `navGroupsFor`), and the account menu (theme, how figures are shown, keyboard
  shortcuts, sign out). It collapses to a 56 px icon rail (`--rail-w-collapsed`; expanded
  `--rail-w` is 240 px) and starts collapsed below 1280 px until the user chooses; the
  choice is kept by `lib/theme.ts::useRailPreference`. Collapsed, each link keeps its
  name as hidden text and gains a tooltip.
- **Top bar** (`TopBar.tsx`): breadcrumbs (`Breadcrumbs.tsx`, from
  `lib/navigation.ts::breadcrumbsFor`, with Company and Schema names resolved) and a
  search button that opens the command palette.
- **Command palette** (`CommandPalette.tsx`, cmdk): Companies and Conversations are
  searched by the server; Reports (by file name), sections and actions (start new
  research, switch theme, collapse the sidebar, show shortcuts) are matched in the
  browser. Nothing is fetched until it is first opened.
- **Keyboard shortcuts** (`lib/shortcuts.ts`, listed by `ShortcutsDialog.tsx`):

  | Keys | Does |
  |---|---|
  | `Ctrl+K` / `⌘K` | Open the command palette (works from anywhere) |
  | `/` | Focus the page's search field (marked `data-page-search`); the palette if there is none |
  | `N` | Start new research |
  | `[` | Collapse or expand the sidebar |
  | `?` | Show the shortcuts |
  | `Esc` | Close a panel, menu or dialog |
  | `J` / `K`, arrows, Enter | Move between rows and open one, in a `DataTable` |
  | Enter / Shift+Enter | Send / new line, in the Research composer |

  The global shortcuts are ignored while focus is in a text field or a modal dialog is
  open.
- `Panels.tsx` is a side-by-side layout that becomes tabs below 1280 px; only
  `components/reports/ResearchReports.tsx` uses it.

### 3.1 Companies list

- The list endpoint carries name, CIN, sector, filing count, latest Fiscal year and last
  activity. Exchange codes and extraction status are looked up per row once the row is on
  screen (§6.4); Workspace membership comes from one call per Workspace.
- Search and filters (sector, latest Fiscal year, extraction status, Workspace; each
  single-select) live in the URL: `?q=`, `?sector=`, `?fy=`, `?status=`, `?workspace=`,
  and `?preview=` for the open preview (`components/companies/list/useListParams.ts`).
- A click or Space on a row opens the preview sheet (identifiers, filings by year with
  status, latest headline figures, Workspaces); Enter opens the Company. Row actions
  include opening research on the Company and uploading a filing.

### 3.2 Research

- Three panes: the Conversation list (search; Pinned, Today, Last 7 days, Older; rename,
  pin, delete), the thread with the composer pinned under it, and the Evidence pane
  (`SidePane`), which is collapsible and also shows a Research report. When the screen is
  too narrow, the list goes behind a button and the Evidence pane lies over the thread.
- A new Conversation starts with a centred composer, the scope picker (Companies, Fiscal
  years, basis) and suggested prompts (`PromptCards`). Companies are the Conversation's
  scope; Fiscal years and basis go with each question as message context and are kept
  per browser session. Pins are kept per device (`lib/researchPrefs.ts`).
- Answers (`AnswerView`): citation chips on cited figures, the verified Claims with their
  sources, and the Claims FDI could not verify in their own section. Streamed text shows
  no verification marks until the stored answer arrives (ADR-0012, ADR-0019).

---

## 4. Main user flows

1. **Sign in** at `/login` (account created with `fdi-admin create-user`).
2. **Create a Company** on `/companies` (**Add company**): name, CIN (validated as 21
   characters, `lib/filings.ts`), sector.
3. **Upload Reports** with **Upload report** in the Company header (or from the Companies
   list): drop one or more PDFs, set each file's Fiscal year (guessed from the file name)
   and report type, upload. Each file goes to `POST /api/v1/companies/{id}/reports`,
   which also starts processing; the drawer then follows each Report's processing, and keeps
   following them while the user moves between tabs (`FilingUploads.tsx`). If the CIN the
   Report prints contradicts the Company, the Report waits for confirmation
   (`ConfirmLink`).
4. **Read a Report** in `FogViewer`: PDF canvas beside Facts, Attention (contested and
   unmapped) and Health panels, built from the `fog_objects`, `fog_mapping` and
   `fog_reason` artifacts as independent queries.
5. **Check the numbers** on the Company's Overview and Financials tabs; every figure opens
   its Evidence.
6. **Research**: ask in `ResearchChat`. The answer streams over the Conversation's SSE
   feed; the activity block shows the plan, specialists, tool calls and any Approval card
   inline. Citation chips open the Evidence pane on the cited page and region. Where at
   least two verified figure Claims state the same Concept in the same unit and basis, a
   comparison table follows the answer (`lib/comparison.ts`). Answer actions: Copy,
   Export (Markdown, or verified figures as CSV — `lib/answerExport.ts`), Open in
   Financials, Ask again (re-sends the question), Open as research report.
7. **Extraction**: edit a schema draft, run it as a dry run over chosen filings, compare
   with the published version's run, publish, run again, export CSV/XLSX.
8. **Process many Reports together** (admins): "New Batch" under Processing asks for a name and a
   spending limit and opens the draft. Choose a Company, tick Reports FDI holds or drop its PDFs
   (four are uploaded at a time; each that is refused says why; leaving
   the page drops those that still wait), then the next Company. Start
   shows the estimate for reading the PDFs and the limit before anything is sent. At its limit
   the Batch is paused: raise the limit, then press Resume. Retry of its Reports is paid for by
   the Batch.
9. **Audit**: `/audit` lists what was done; admins see everyone's events.

---

## 5. Components

`frontend/components/` is grouped by area.

| Folder | Contents |
|---|---|
| `ui/` | The design-system primitives, exported from `index.ts` and shown at `/design-system`: `Button`/`IconButton` (an icon-only button requires a label), `Input`, `Search`, `Select`, `Combobox`, `Tabs`, `Menu`, `Popover`, `Tooltip`, `Dialog`, `Sheet`, `Drawer`, `Toast`, `Table`, `DataTable`, `StatCard`, `Sparkline`, `StatusPill`/`ExtractionPill`, `StatusMark`/`Badge`, `Skeleton`, `EmptyState`, `ErrorState`/`PageTitle` (`Feedback.tsx`), `FileDrop`, `Kbd`/`Shortcut`, `CopyButton`/`Identifier`, `Crumbs`. `overlay.tsx` holds the focus and Escape mechanics Dialog, Sheet and Drawer share. `DataTable` is the base for lists: client-side sorting, column visibility remembered per table, all-empty columns hidden by default, row actions, keyboard row navigation, loading, error and empty states |
| `shell/` | `AppShell`, `Sidebar`, `TopBar`, `Breadcrumbs`, `CommandPalette`, `ShortcutsDialog`, `AuthGate`, `Panels` (§3) |
| `processing/` | `ReportProcessing`: a Report's state, its Search and its Figures, its steps, in the API's words; `RetryProcessing`: Retry, which shows the cost and asks first unless it is free. `Announcements`: the page's one live region for a changed status. None knows a screen: give them the status a list has, or they ask for it. `BatchList`, `NewBatch` and `BatchDetail` (with `AddReports`, `UploadList`, `BatchReports`, `StartBatch`, `LimitDialog`) are the Batch screen; `ProcessingGate` keeps the area to admins |
| `companies/` | `CompanyShell`, `CompanyOverview`, `CompanyFilings`, `AddFilingDrawer`, `FilingUploads`, `CompanyForm`, `ConfirmLink`, `FinancialHistory`, `EvidenceSheet`, `MetricWorkbench`, `CompanyResearch`, `CompanyActivity`, `Segmented`, `SourceButton` |
| `companies/list/` | The Companies list: `FilterBar`, `SummaryStrip`, `AwaitingBanner`, `CompanyPreview`, `UploadFiling`, `cells`, `workspaces`, `useListParams` (URL state), `data` and `figures` (per-row lookups and preview figures) |
| `research/` | `chat/` (`ResearchChat`, `ConversationList`, `ChatMessage`, `Composer`, `ScopePicker`, `PromptCards`, `ActivityBlock`, `ApprovalCard`, `ComparisonTable`, `Markdown`), `AnswerView`, `CitationMark` (with `CitationChip`), `SidePane`, `ResearchSessionView`, `Timeline`, `StatusMark` (a Claim's verification mark) |
| `evidence/` | `EvidencePanel`: the one "where did this come from" panel; resolves an Evidence id via `/api/v1/evidence/{id}` and draws the page with the region |
| `reports/` | `ResearchReports`, `ReportPreview` |
| `schemas/` | `SchemaList`, `SchemaWorkspace`, `SchemaEditor`, `ModuleTree`, `FieldEditor`, `VersionsPanel`, `ExtractionTab` |
| `extraction/` | `RunPanel`, `RunsList`, `RunResults`, `ValueCell`, `CompareRuns`, `CompanyExtraction` |
| `audit/`, `activity/` | `AuditLog`, `AuditEventDetail`, `RunDetail` |
| `prompts/` | `OperationList`, `OperationEditor`, `PromptDraft`, `ModelDraft`, `EvalPanel`, `HistoryPanel` |
| `fog/` | `FogViewer`, `FactsPanel`, `AttentionPanel`, `HealthPanel` |
| `viewer/` | `PdfCanvas` (pdfjs page with provenance rings) |
| `data/` | `RefMark` (the page-reference chip) |
| `design-system/` | `Showcase`, the `/design-system` page |

---

## 6. `lib/` — the data layer

### 6.1 Session and requests

- **`lib/auth.ts`** (ADR-0002): the access token (~15 min) lives only in module memory,
  never in `localStorage`. The refresh token is an httpOnly cookie the code cannot read;
  `restoreSession` trades it for a new access token after a reload. All refreshes share
  one in-flight promise because rotation burns the presented cookie. `authorizedFetch`
  attaches the bearer and retries once after a silent refresh on 401. `ApiError` carries
  the HTTP status so retry policy branches on data.
- **`lib/api.ts`**: `request<T>()` wrapper plus the few legacy, non-`/api/v1` calls still
  used (`/documents`, artifacts, `pdfUrl` → `GET /documents/{id}/file`, proxied
  through the API so MinIO needs no CORS).
- **`lib/api/v1client.ts`**: the `/api/v1` endpoint catalogue. Every request and response
  type comes from the generated `lib/api/v1.d.ts` via `lib/api/schema.ts`, which names
  the shapes and hand-writes only the JSON bodies the backend types as `dict` (Claims,
  citations, bounding regions).
- **Generated types**: `lib/api/v1-openapi.json` is generated by the backend
  (`python -m fdi.api.openapi > ../frontend/lib/api/v1-openapi.json`, run from
  `backend/`). `backend/tests/unit/test_v1_openapi_snapshot.py` checks the JSON matches
  the backend; `pnpm check:api` checks `v1.d.ts` matches the JSON. A backend shape change
  must regenerate both. Query-string names are not covered by the types, so
  `test/api-query-params.test.ts` checks each one `v1client.ts` sends against the snapshot.

### 6.2 Streaming and run state

- **`lib/sse.ts`** (ADR-0014): server-sent events over `fetch`, not `EventSource`, because
  `EventSource` cannot send an `Authorization` header. It parses the event-stream format
  incrementally, reconnects with `Last-Event-ID` so the server resumes after the last
  event, and falls back to polling the event-page endpoint if streaming keeps failing.
- **`lib/useEventFeed.ts`**: React hook over `subscribeEvents` for
  `/api/v1/agent-runs/{id}/events` and `/api/v1/conversations/{id}/events`.
- **`lib/answerStream.ts`** (ADR-0019): folds `answer.delta` / `answer.completed` events
  into a run's answer. Streamed text is shown as in progress until `answer.completed`
  delivers the stored message with its Claims and citations. Pure and idempotent, so a
  replay after reload draws the same thread.
- **`lib/activity.ts`** (ADR-0021): folds run events into the inline activity block (plan
  checklist, specialists with nested tool calls, Approvals, how the run ended).
  De-duplicated by id and ordered by `seq`.
- **`lib/timeline.ts`**, **`lib/claims.ts`**, **`lib/evidence.ts`**: labels for
  specialists/tools, Claim and Evidence helpers.

### 6.3 Other modules

| Module | Purpose |
|---|---|
| `navigation.ts` | `SECTIONS`, `ADMIN_SECTIONS`, `NAV_GROUPS`, `navGroupsFor`, `sectionOf`, `breadcrumbsFor` |
| `shortcuts.ts` | The global shortcut listener, `SHORTCUTS` (the help list), `focusPageSearch`, `useModKey` |
| `theme.ts` | Theme (`fdi-theme`) and sidebar collapse (`fdi-rail`) preferences, in `localStorage` and on `<html>` |
| `preferences.ts` | How figures are printed (crore / lakh / million, negatives), in `localStorage` |
| `format.ts` | `formatMoney`, `formatChange`, `formatFiscalYear` (`FY2025-26`), `formatRelative`, en-IN grouping, and the older amount/percent/date helpers |
| `companyFigures.ts` | Rules for reading Overview and Financials figures off the financial history (when to rescale; year-on-year change only against the immediately preceding year) |
| `workspace.ts` | The remembered Workspace and the Companies link that carries it |
| `researchPrefs.ts` | Pinned Conversations and pane open/closed state, per device (the API has no pin) |
| `comparison.ts` | The comparison table built from an answer's verified figure Claims |
| `answerExport.ts` | An answer as Markdown with numbered sources, and its verified figures as CSV |
| `filings.ts` | Report types, CIN validation/normalisation, Fiscal-year guessing and grouping |
| `processing.ts` | What happens to a Report: `useProcessing` (one Report, followed while it moves), `pollInterval`/`listPollInterval` (how often to ask) and `useRetry`. The words and the step list come from the API |
| `batches.ts` | Batches: the queries and how often they ask, the counts, one change at a time (`useBatchAction`), and the amounts (`parseInr`, `enoughLimit`) |
| `fog.ts` | Never-throwing readers over the three FOG artifacts (basis choice, facts, contested, unmapped, health) |
| `extraction.ts`, `schemaDraft.ts` | Extraction run helpers; local schema-draft editing |
| `audit.ts` | Audit log filters and URL state |
| `llmRegistry.ts` | Registry calls and `useRegistryAccess` (admin check, keyed on sign-in generation) |
| `concepts.ts`, `markdown.ts`, `documents.ts`, `returnTo.ts`, `types.ts` | Concept lookups, safe Markdown, document labels, login return address, legacy types |

### 6.4 Fetching conventions

- Live data uses SSE (§6.2). Everything else polls with TanStack Query `refetchInterval`
  functions that stop when the data is terminal — for example a Company's Reports every
  5 s while one is being processed and every 15 s while all that move only wait (a retry, a
  service, Reports ahead); one request brings every Report's status, and the upload drawer
  reads the same one (`components/companies/companyReports.ts`). Also extraction runs every 2 s and run results every 4 s
  while live, Research reports every 3 s while generating, run detail every 3 s while
  active.
- The Companies list looks up what its endpoint does not carry (exchange codes, extraction
  status) per row once the row is on screen, a few at a time, cached for five minutes
  under the Company page's own query keys (`components/companies/list/data.ts`), and says
  so wherever a number depends on lookups still coming in. The backend changes that would
  remove these lookups are listed as "Backend asks" in
  [`docs/redesign/PLAN.md`](../redesign/PLAN.md#6-backend-asks).
- React list keys are ids, never display labels.

---

## 7. Design system — quiet precision (`app/globals.css`, ADR-0028)

ADR-0028 supersedes the palette, type, marks and navigation-count decisions of ADR-0017
("Monochrome Ledger"). ADR-0017's redirects, "contrast is a test" and "a state is never
colour alone" still stand. The redesign's audit, plan and as-built notes are in
[`docs/redesign/`](../redesign/PLAN.md), with screenshots of the screens in both themes.

The rules, from the file header:

1. **The accent means "you can act on this"** — the primary button, links, the focus ring,
   the active navigation item, the selected row. Nothing else, and at most one filled
   accent button in a view.
2. **Every other hue is a meaning** — positive, negative, warning, verified, unverified —
   and is never drawn alone: a glyph and a word go with it (`components/ui/StatusPill.tsx`).
3. **No pure black and no pure white**, in either theme.

Token layers (in `:root`, with a dark set under `prefers-color-scheme: dark` and
`:root[data-theme="dark"]`, which must be identical; `[data-theme-scope]` lets the
`/design-system` page show both themes side by side):

| Layer | Tokens |
|---|---|
| Surfaces | `--bg`, `--surface-1/2/3`, `--scrim` |
| Borders | `--border-subtle`, `--border-strong` |
| Text | `--text-primary`, `--text-secondary`, `--text-tertiary` |
| Accent | `--accent`, `--accent-hover`, `--accent-subtle`, `--accent-fg`, `--focus` |
| Meaning | `--positive`, `--negative`, `--warning`, `--verified`, `--unverified`, each with `-subtle`, all but positive with `-border`; `--pdf-mark` (not theme-flipped, since a PDF page is always light) |
| Type | `--font-sans` (Inter), `--font-mono` (IBM Plex Mono), `--text-xs..2xl` (12, 13, 14, 16, 20, 24, 32 px), `--leading-*`, `--weight-*` (400, 500, 600) |
| Space & structure | `--sp-*` (4 px grid), `--radius-sm`/`--radius`/`--radius-lg` (4, 6, 10 px), `--shadow-sm/md/lg`, `--dur-fast/base/slow` (120, 160, 200 ms) and `--ease-out`, `--rail-w`, `--rail-w-collapsed`, `--chrome-h`, `--drawer-w`, `--z-*` |

- The `@theme inline` block maps these tokens to Tailwind utilities (`bg-surface-1`,
  `text-fg-muted`, `border-line`, `text-accent`, …) and switches off Tailwind's stock
  palette, type scale, radii and shadows. New components are styled only with those
  utilities.
- Motion is switched off under `prefers-reduced-motion`.
- Figures are printed one way (`lib/format.ts`): ₹, Indian grouping, the unit always
  labelled, Fiscal years as `FY2025-26`. The reader's crore / lakh / million choice
  (`lib/preferences.ts`, in the account menu) changes how a number is printed, never the
  number.
- **Legacy aliases.** The Monochrome Ledger names (`--paper`, `--leaf`, `--ink`,
  `--tether`, `--tick`, `--flag`, `--state-*`, `--font-display`, `--elev-*`, …) remain in
  `globals.css` as aliases of the new tokens, together with a few global classes
  (`.input`, `.eyebrow`, `.ledger-table`). The components still on them are listed in
  [`docs/redesign/PLAN.md` §7](../redesign/PLAN.md#7-as-built). New code uses the new
  tokens; a component that still uses a global class must not mix it with utilities for
  the same property, because the unlayered global rules win.

The theme choice is in the account menu and the command palette; it stores `fdi-theme` in
`localStorage`, and with no stored choice the OS preference applies.

---

## 8. Tests

### 8.1 Vitest

`vitest.config.mts`: jsdom, globals, `@` alias, excludes `e2e/` and `.next/`. 69 test
files, mostly beside their sources. Harness in `frontend/test/`: `setup.ts` (jest-dom, MSW
server that errors on unhandled requests, `next/navigation` mock), `handlers.ts`,
`render.tsx`, fixtures. Guard tests:

- `test/design-system.test.ts` — scans `app/` and `components/`: no literal colours
  (`#…`, `rgb()`, `hsl()`), no raw font sizes, no arbitrary Tailwind values that carry a
  literal (naming a token such as `w-(--rail-w)` is fine), no stock Tailwind palette
  classes.
- `test/contrast.test.ts` — reads `globals.css`: every text pair ≥ 4.5:1 and every control
  boundary and ring ≥ 3:1 (WCAG 2.2 AA) in both themes; the two dark-theme blocks match;
  every colour token has a dark value; no token is pure black or white; the focus ring
  uses the focus token; motion is silenced under reduced motion.
- `test/api-query-params.test.ts` — every query parameter the API client sends is one the
  snapshot declares.
- `test/abort-signal.test.ts`, `test/form-data.test.ts` — guard jsdom/Node 24 realm
  issues with `AbortSignal` and `FormData` in `fetch`.
- `next.config.test.ts` — the legacy redirects.
- `components/ui/primitives.test.tsx`, `system.test.tsx`, `overlay.test.tsx` — keyboard
  and ARIA behaviour of the primitives (including `DataTable` row navigation and `Menu`).
- `components/shell/Sidebar.test.tsx` and `lib/navigation.test.ts` — the navigation
  groups (Configure only for admins).

### 8.2 Playwright workflows

`playwright.config.ts`, `frontend/e2e/`: three workflow specs (`workflow-a-extraction`,
`workflow-b-investigation`, `workflow-c-comparison`) against a running stack. They skip
unless `E2E_BASE_URL`, `E2E_EMAIL` and `E2E_PASSWORD` are set (`E2E_COMPANY` picks the
Company, default "Reliance"), spend real Azure calls, and are not run in CI. Their
selectors were updated for the redesign but, per the redesign plan, they were not run
against it (they need a live backend):

```sh
E2E_BASE_URL=http://localhost:3000 E2E_EMAIL=... E2E_PASSWORD=... pnpm run e2e
```

`report-processing` and `batch` run against the backend's processing harness instead, whose
Azure is a fake, or with `E2E_MOCK_API=1` against made-up answers (`frontend/README.md`).

### 8.3 Screenshots and accessibility

`scripts/shots/run.mjs` opens the signed-in screens with every API call answered from
fixtures (`scripts/shots/fixtures*.mjs`; the screens are listed in `shots*.mjs`), so it
needs no backend and no credentials. It needs a dev server (`BASE`, default
`http://localhost:3100`) and a Chromium (`PW_CHANNEL`, default `msedge`).

```sh
node scripts/shots/run.mjs <out-dir> [name-filter]          # screenshots, both themes
AXE=1 node scripts/shots/run.mjs <out-dir> [name-filter]    # axe-core instead
```

With `AXE=1` it runs axe-core (tags `wcag2a`, `wcag2aa`, `wcag21a`, `wcag21aa`) on each
screen in both themes and exits non-zero on any violation. axe-core is not a direct
dependency; the script resolves it from the pnpm store. The redesign's accessibility pass
(commit 73395c9) recorded no violations on any mocked screen. The script is not run in CI.

### 8.4 CI

CI's frontend job runs `pnpm install --frozen-lockfile`, `lint`, `typecheck`,
`check:api`, `pnpm exec vitest run`, and `build` (see
[07-setup-and-operations](07-setup-and-operations.md)).
