# 06 · Frontend Reference — Sections, Data Layer, Design System

> Part of the FDI technical documentation set ([index](README.md)). Refreshed 2026-12-12
> against `main`. The UI is a Next.js App Router client app in `frontend/`, organised
> into four sections plus an admin-only Prompts & models screen (ADR-0014, ADR-0017).

---

## 1. Stack at a glance

| Layer | Technology |
|---|---|
| Framework | Next.js 16.2.10 (App Router). Route pages are client components (`"use client"`); `next.config.ts` sets `output: "standalone"` and the legacy redirects (§2.3) |
| UI runtime | React 19.2.4 / react-dom 19.2.4 |
| Server state | TanStack Query 5 (the only data layer) |
| PDF | pdfjs-dist 4, drawn directly on a canvas so provenance boxes share its coordinate space |
| Styling | Tailwind 4 plus the CSS custom-property design system in `app/globals.css` |
| Language | TypeScript 5, `strict`, alias `@/* → ./*` |
| API types | `openapi-typescript` 7.13.0 generates `lib/api/v1.d.ts` from the committed `lib/api/v1-openapi.json` |
| Unit tests | Vitest 3 + Testing Library + MSW 2, jsdom |
| Browser tests | Playwright 1.65.1 (opt-in, `frontend/e2e/`) |
| Package manager | pnpm 9.15.9 via corepack (`packageManager` pin). `package-lock.json` is a stray file; `pnpm-lock.yaml` is the lockfile CI installs from |
| Runtime | Node 24 (CI and both frontend images) |
| Fonts | `next/font`: Archivo (display), Public Sans (body), IBM Plex Mono (numbers) |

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

### 2.1 The four sections and the admin screen

The rail (`components/shell/Spine.tsx`) draws exactly the four sections from
`lib/navigation.ts` (`SECTIONS`), then `ADMIN_SECTIONS` for admins.

| Section | Routes | Main component |
|---|---|---|
| **Companies** | `/companies` — table of Companies (name, CIN, sector, filing count, latest Fiscal year, last activity), search by name/alias/ticker/CIN, Workspace filter, Reports awaiting confirmation, **Create company** | `app/companies/page.tsx` |
| | `/companies/[companyId]` — Company frame with three tabs: **Filings** (the Company page itself; Reports grouped by Fiscal year, **Add filing** drawer), **Financials** (`/financials`), **Research** (`/research`, which also covers `/research-reports`) | `components/companies/CompanyShell.tsx`, `CompanyFilings.tsx` |
| | `/companies/[companyId]/reports/[docId]` — one Report in the provenance viewer | `components/fog/FogViewer.tsx` |
| | `/companies/[companyId]/financials` — Fiscal-year table of chosen Concepts and basis, restatements marked, plus the Metric workbench | `components/companies/FinancialHistory.tsx`, `MetricWorkbench.tsx` |
| | `/companies/[companyId]/research` — Conversations scoped to this Company | `components/research/chat/CompanyConversations.tsx` |
| | `/companies/[companyId]/research-reports` — generate, preview and download Research reports | `components/reports/ResearchReports.tsx` |
| **Research** | `/research` — new Conversation (`?company=` pre-scopes it); `/research/[conversationId]` — an existing one | `components/research/chat/ResearchChat.tsx` |
| | `/research/sessions/[sessionId]` — a saved Research session (Findings, Claims, Evidence snapshots, saved results, reports) | `components/research/ResearchSessionView.tsx` |
| **Schemas & Extraction** | `/schemas` — all Extraction schemas, system schemas first; **New schema**, **Fork** | `components/schemas/SchemaList.tsx` |
| | `/schemas/[schemaId]` — tabs **Editor** (draft: Save, Validate, Publish as vN+1 with a change note, Discard), **Versions**, **Extraction** (run a version or the draft as a dry run, review values, compare runs, export) | `components/schemas/SchemaWorkspace.tsx` |
| **Audit log** | `/audit` — Audit events grouped by day; filters, `?event=` and `?run=` in the URL; `?run=` opens the Agent run drawer | `components/audit/AuditLog.tsx`, `components/activity/RunDetail.tsx` |
| **Prompts & models** (admin only) | `/prompts` — every LLM Operation with live prompt/model and pending drafts; `?op=` opens draft editor, model draft, eval and approval, history with rollback | `components/prompts/` |

Other routes:

- `/login` — email + password form. No sign-up or reset link; accounts come from
  `fdi-admin` (see [07](07-setup-and-operations.md)).
- `/` — redirects to `/companies`.
- `/documents/[docId]` — a Report outside a Company. It redirects to the Report's Company
  page when it is filed under one; otherwise it renders `FogViewer` here.
- `/companies/[companyId]/reports` and `/companies/[companyId]/extraction` — kept only to
  forward old links (to the Company page, and to the schema's Extraction tab).

### 2.2 Layout and providers

- `app/layout.tsx` sets the fonts as CSS variables and runs an inline script that sets
  `data-theme` from `localStorage["fdi-theme"]` before first paint. It wraps the app in
  `Providers` and `AuthGate`.
- `app/providers.tsx`: `QueryClientProvider` (`staleTime` 5 s; `retryUnlessAnswered` never
  retries a 4xx `ApiError` and retries 5xx/network failures once) and `ToastProvider`.
- `components/shell/AuthGate.tsx`: client-side login wall. `/login` renders bare;
  everything else restores the session and otherwise sends the user to `/login` with a
  return address. The API is the real gate — every route except auth and health returns
  401 without a bearer token.

### 2.3 Legacy redirects (`next.config.ts`)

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

## 3. Main user flows

1. **Sign in** at `/login` (account created with `fdi-admin create-user`).
2. **Create a Company** on `/companies`: name, CIN (validated as 21 characters,
   `lib/filings.ts`), sector.
3. **Add filings** from the Company page: drop one or more PDFs, set each file's Fiscal
   year (guessed from the file name) and report type, upload. Each file goes to
   `POST /api/v1/companies/{id}/reports`, which also starts processing; the drawer then
   follows each Report's stages. If the CIN the Report prints contradicts the Company,
   the Report waits for confirmation (`ConfirmLink`).
4. **Read a Report** in `FogViewer`: PDF canvas beside Facts, Attention (contested and
   unmapped) and Health panels, built from the `fog_objects`, `fog_mapping` and
   `fog_reason` artifacts as independent queries.
5. **Research**: ask in `ResearchChat`. The answer streams over the Conversation's SSE
   feed; the activity block shows the plan, specialists, tool calls and any Approval card
   inline. Citations open the Evidence panel on the cited page and region.
6. **Extraction**: edit a schema draft, run it as a dry run over chosen filings, compare
   with the published version's run, publish, run again, export CSV/XLSX.
7. **Audit**: `/audit` lists what was done; admins see everyone's events.

---

## 4. Components

`frontend/components/` is grouped by area. Notable pieces:

| Folder | Contents |
|---|---|
| `shell/` | `Spine` (rail: four sections, admin section, Workspace switcher, theme toggle, user menu; collapsible; top bar on phones), `AuthGate`, `Breadcrumbs` (from `lib/navigation.ts::breadcrumbsFor`), `PageHeader`, `Panels` |
| `ui/` | Shared primitives: `Button`, `Input`, `Select`, `Tabs`, `Table`, `Dialog`, `Drawer`, `Toast`, `Skeleton`, `EmptyState`, `FileDrop`, `StatusMark` (the four states, always glyph + word + colour) |
| `companies/` | `CompanyShell`, `CompanyFilings`, `AddFilingDrawer`, `CompanyForm`, `ConfirmLink`, `FinancialHistory`, `MetricWorkbench` |
| `research/` | `chat/` (`ResearchChat`, `ConversationList`, `ChatMessage`, `Composer`, `ScopePicker`, `ActivityBlock`, `ApprovalCard`, `Markdown`, `CompanyConversations`), `AnswerView`, `CitationMark`, `ResearchSessionView`, `Timeline`, `StatusMark` (a Claim's verification mark) |
| `evidence/` | `EvidencePanel`: the one "where did this come from" panel; resolves an Evidence id via `/api/v1/evidence/{id}` and draws the page with the region |
| `reports/` | `ResearchReports` |
| `schemas/` | `SchemaList`, `SchemaWorkspace`, `SchemaEditor`, `ModuleTree`, `FieldEditor`, `VersionsPanel`, `ExtractionTab` |
| `extraction/` | `RunPanel`, `RunsList`, `RunResults`, `ValueCell`, `CompareRuns`, `CompanyExtraction` |
| `audit/`, `activity/` | `AuditLog`, `AuditEventDetail`, `RunDetail` |
| `prompts/` | `OperationList`, `PromptDraft`, `ModelDraft`, `EvalPanel`, `HistoryPanel` |
| `fog/` | `FogViewer`, `FactsPanel`, `AttentionPanel`, `HealthPanel` |
| `viewer/` | `PdfCanvas` (pdfjs page with provenance rings); `ReportViewer` and `FieldList` remain in the tree but no route renders them |
| `data/` | `Value`, `RefMark` (the `»pNN` provenance mark) |
| `pipeline/` | `StageGraph` — not used by any route |

---

## 5. `lib/` — the data layer

### 5.1 Session and requests

- **`lib/auth.ts`** (ADR-0002): the access token (~15 min) lives only in module memory,
  never in `localStorage`. The refresh token is an httpOnly cookie the code cannot read;
  `restoreSession` trades it for a new access token after a reload. All refreshes share
  one in-flight promise because rotation burns the presented cookie. `authorizedFetch`
  attaches the bearer and retries once after a silent refresh on 401. `ApiError` carries
  the HTTP status so retry policy branches on data.
- **`lib/api.ts`**: `request<T>()` wrapper plus the few legacy, non-`/api/v1` calls still
  used (`/documents`, stages, artifacts, `pdfUrl` → `GET /documents/{id}/file`, proxied
  through the API so MinIO needs no CORS).
- **`lib/api/v1client.ts`**: the `/api/v1` endpoint catalogue. Every request and response
  type comes from the generated `lib/api/v1.d.ts` via `lib/api/schema.ts`, which names
  the shapes and hand-writes only the JSON bodies the backend types as `dict` (Claims,
  citations, bounding regions).
- **Generated types**: `lib/api/v1-openapi.json` is generated by the backend
  (`python -m fdi.api.openapi > ../frontend/lib/api/v1-openapi.json`, run from
  `backend/`). `backend/tests/unit/test_v1_openapi_snapshot.py` checks the JSON matches
  the backend; `pnpm check:api` checks `v1.d.ts` matches the JSON. A backend shape change
  must regenerate both.

### 5.2 Streaming and run state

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
- **`lib/jobs.ts`**, **`lib/useJob.ts`**: submit and follow `api_job`s; the job id is
  kept in `localStorage` so a reload can pick the job up again.

### 5.3 Other modules

| Module | Purpose |
|---|---|
| `navigation.ts` | `SECTIONS`, `ADMIN_SECTIONS`, `sectionOf`, `breadcrumbsFor` |
| `filings.ts` | Report types, CIN validation/normalisation, Fiscal-year guessing and grouping |
| `stages.ts` | Client copy of the stage DAG (21 stages, terminal `fog_reason`), used by `AddFilingDrawer` to show progress. It does not list the backend's `issuer` stage |
| `fog.ts` | Never-throwing readers over the three FOG artifacts (basis choice, facts, contested, unmapped, health) |
| `extraction.ts`, `schemaDraft.ts` | Extraction run helpers; local schema-draft editing |
| `audit.ts` | Audit log filters and URL state |
| `llmRegistry.ts` | Registry calls and `useRegistryAccess` (admin check, keyed on sign-in generation) |
| `concepts.ts`, `format.ts`, `markdown.ts`, `documents.ts`, `returnTo.ts`, `theme.ts`, `types.ts` | Concept lookups, en-IN number formatting, safe Markdown, document labels, login return address, theme toggle, legacy types |

### 5.4 Fetching conventions

- Live data uses SSE (§5.2). Everything else polls with TanStack Query `refetchInterval`
  functions that stop when the data is terminal — for example Company filings every 5 s
  while a Report is still being read, extraction runs every 2–4 s, Research reports every
  3 s while generating, run detail every 3 s while active.
- React list keys are ids, never display labels.

---

## 6. Design system — Monochrome Ledger v2 (`app/globals.css`, ADR-0017)

Monochrome (black, white, warm off-white) built around the cross-reference motif of a
printed annual report. Two rules from the file header:

1. **`--tether` means provenance only.** It is ink, carried by underline and weight, and
   appears only where the UI says "this figure came from there" — never on a button,
   link, focus ring or decoration.
2. **Hue is spent only on state, never alone.** Four states have `fg`/`bg`/`line` token
   triples: running, awaiting approval, failed, verified. Running and verified stay ink;
   awaiting approval and failed carry a hue. Every state is drawn with a glyph and a word
   as well (`components/ui/StatusMark.tsx`).

Token layers (in `:root`, with a full dark set under `prefers-color-scheme: dark` and
`[data-theme="dark"]`, which must be identical):

| Layer | Tokens |
|---|---|
| Surfaces & elevation | `--paper`, `--leaf`, `--leaf-2`, `--raised`, `--surface-0..3`, `--elev-0..3`, `--shadow-*`, `--scrim` |
| Ink & lines | `--ink`, `--ink-soft`, `--ink-faint`, `--rule`, `--rule-soft`, `--line-strong`, `--focus`, `--hairline` |
| Marks | `--tether`, `--tick`, `--flag` and their `-wash` variants; `--pdf-mark` (not theme-flipped, since a PDF page is always light) |
| State | `--state-{running,awaiting,failed,verified}-{fg,bg,line}` |
| Type | `--font-display`, `--font-body`, `--font-data`, `--text-2xs..2xl`, `--leading-*`, `--weight-*` |
| Space & structure | `--sp-*`, `--radius*`, `--rail-w`, `--rail-w-collapsed`, `--chrome-h`, `--drawer-w`, `--chat-col`, `--z-*` |

The theme toggle stores `fdi-theme` in `localStorage`; with no stored choice the OS
preference applies.

---

## 7. Tests

**Vitest** (`vitest.config.mts`: jsdom, globals, `@` alias, excludes `e2e/` and
`.next/`). 58 test files, mostly beside their sources. Harness in `frontend/test/`:
`setup.ts` (jest-dom, MSW server that errors on unhandled requests, `next/navigation`
mock), `handlers.ts`, `render.tsx`, fixtures. Guard tests in the same folder:

- `test/design-system.test.ts` — no literal colours (`#…`, `rgb()`, `hsl()`) and no raw
  font sizes in `app/` or `components/`; `var(--tether)` only in the four provenance
  components on its allowlist (`RefMark`, `CitationMark`, `EvidencePanel`, `PdfCanvas`).
- `test/contrast.test.ts` — reads `globals.css` and checks every text pair ≥ 4.5:1 and
  every non-text pair ≥ 3:1 (WCAG 2.2 AA) in both themes, and that the two dark-theme
  blocks match.
- `test/abort-signal.test.ts`, `test/form-data.test.ts` — guard jsdom/Node 24 realm
  issues with `AbortSignal` and `FormData` in `fetch`.
- `next.config.test.ts` — the legacy redirects.

**Playwright** (`playwright.config.ts`, `frontend/e2e/`): three workflow specs
(`workflow-a-extraction`, `workflow-b-investigation`, `workflow-c-comparison`) against a
running stack. They skip unless `E2E_BASE_URL`, `E2E_EMAIL` and `E2E_PASSWORD` are set
(`E2E_COMPANY` picks the Company, default "Reliance"), spend real Azure calls, and are not
run in CI:

```sh
E2E_BASE_URL=http://localhost:3000 E2E_EMAIL=... E2E_PASSWORD=... pnpm run e2e
```

CI's frontend job runs `pnpm install --frozen-lockfile`, `lint`, `typecheck`,
`check:api`, `pnpm exec vitest run`, and `build` (see
[07-setup-and-operations](07-setup-and-operations.md)).
