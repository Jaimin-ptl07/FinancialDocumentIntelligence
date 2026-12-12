# FDI frontend redesign: Phase 0 audit

Audited 2026-12-12 against `origin/main` (the local `main` is 15 commits behind; the only frontend difference is a small change to `ChatMessage.tsx` and its test). All paths are relative to `frontend/` unless they start with `docs/` or `backend/`.

No code was changed. The phased plan is in [PLAN.md](PLAN.md).

## 1. Summary

- The frontend is a small, disciplined Next.js app with a hand-rolled design system. Nothing in the brief needs a new framework.
- **The brief reverses three decisions the repo currently enforces with tests** (ADR-0017): the monochrome palette with no accent, "exactly four navigation sections", and mono uppercase labels. These need a superseding ADR and test updates, not just new CSS. See section 7.
- Most of what the brief asks for is already served by the backend. Sixteen items need a workaround or a backend change; they are listed in section 8 and repeated as "Backend asks" in the plan.
- The local install in this clone is broken (section 9), so the baseline could not be confirmed green here. Lint passes.

## 2. Stack

| Concern | What is used today |
|---|---|
| Framework | Next.js 16.2.10, App Router, React 19.2.4, `output: "standalone"` |
| Rendering | Every page is a thin client component. No server data fetching, no route groups, no `loading.tsx`, `error.tsx` or `not-found.tsx` |
| Styling | One global stylesheet, `app/globals.css` (1,818 lines, about 160 class rules), plus inline `style={{…}}` objects that reference CSS variables (663 of them). Tailwind v4 is installed but used for about ten layout utilities (`flex`, `items-center`, `sr-only`) |
| Component library | None. Fourteen hand-written primitives in `components/ui/` |
| Icons | None. Unicode glyphs (`▦ ◎ ▤ ☰ ¶ ◉ ☀ ☾ ✎ ×`) |
| Data fetching | TanStack Query 5. `staleTime` 5 s, never retries a 4xx, one retry otherwise (`app/providers.tsx`) |
| Live data | Server-sent events over `fetch` (`lib/sse.ts`, `lib/useEventFeed.ts`), with a polling fallback |
| API types | Generated from a committed OpenAPI snapshot (`lib/api/v1-openapi.json` → `lib/api/v1.d.ts`), drift-checked by `scripts/check-api-types.mjs` |
| Auth | Access token in module memory, refresh token in an httpOnly cookie, client-side `AuthGate` around the shell (`lib/auth.ts`, `components/shell/AuthGate.tsx`) |
| Global state | None beyond React Query, a toast context, and two `localStorage` preferences |
| PDF | `pdfjs-dist` 4, drawn by `components/viewer/PdfCanvas.tsx` |
| Tests | Vitest 3 + Testing Library + MSW (58 test files, 469 tests); Playwright 1.65 for three opt-in end-to-end workflows that need a running stack and credentials |
| Fonts | `next/font/google`: Archivo (display), Public Sans (body), IBM Plex Mono (data) |

### How theming works

- Tokens are CSS custom properties on `:root` in `app/globals.css`.
- The dark theme is written twice, and a test asserts the two copies are identical: once under `@media (prefers-color-scheme: dark)` for `:root:not([data-theme="light"])`, and once for `:root[data-theme="dark"]`.
- A synchronous script in `<head>` (`app/layout.tsx`) reads `localStorage["fdi-theme"]` and sets `data-theme` on `<html>` before first paint. With nothing saved, the OS preference decides.
- `lib/theme.ts` exposes `useTheme()` and `useRailPreference()` through `useSyncExternalStore`. The sidebar's collapse preference is saved as `localStorage["fdi-rail"]`.

## 3. Routes

Every route except `/login` renders inside `Providers → Suspense → AuthGate → (Spine + Breadcrumbs + page)`.

| URL | Renders | Query params | Notes |
|---|---|---|---|
| `/` | none | none | Server redirect to `/companies` |
| `/login` | Login form, no shell | reads `next` | Returns to a same-origin path only (`lib/returnTo.ts`) |
| `/companies` | Companies table, create dialog, workspace filter | reads `workspace`, `q` (initial value only); writes `workspace` | Links to `/companies/{id}?confirm={doc}` |
| `/companies/[companyId]` | `CompanyShell` + `CompanyFilings` | reads `confirm` | The Filings tab is the Company page itself |
| `/companies/[companyId]/financials` | `FinancialHistory` | none | |
| `/companies/[companyId]/research` | `CompanyConversations` | reads legacy `conversation` | Redirects to `/research/{conversation}` when set |
| `/companies/[companyId]/research-reports` | `ResearchReports` | none | Not a tab any more, still reachable |
| `/companies/[companyId]/reports` | none | reads `confirm` | Redirects to `/companies/{id}?confirm=…` |
| `/companies/[companyId]/reports/[docId]` | `FogViewer` | none | |
| `/companies/[companyId]/extraction` | none | none | Client redirect to `/schemas/{id}?tab=extraction&company={cid}` |
| `/documents/[docId]` | `FogViewer` | none | Redirects under the Company once the Report is filed |
| `/research` | `ResearchChat` (new conversation) | reads `company` | |
| `/research/[conversationId]` | `ResearchChat` | none | |
| `/research/sessions/[sessionId]` | `ResearchSessionView` | none | |
| `/schemas` | `SchemaList` | none | |
| `/schemas/[schemaId]` | `SchemaWorkspace` | reads and writes `tab` (`editor`, `versions`, `extraction`) and `company` | |
| `/audit` | `AuditLog` | reads and writes `user`, `path`, `company`, `action`, `from`, `to`, `q`, `event`, `run` | |
| `/prompts` | Prompt and model registry | reads `op` | In the navigation for admins only |

Legacy redirects (`next.config.ts`, all temporary): `/documents` → `/companies`, `/ingest` → `/companies`, `/schema` → `/schemas`, `/activity` → `/audit`, `/activity/:runId` → `/audit?run=:runId`, `/analytics` → `/companies`, `/costing` → `/companies`, `/documents/:docId/costing` → `/documents/:docId`. They are unit-tested in `next.config.test.ts`.

## 4. API calls per route

All calls go through `authorizedFetch` (`lib/auth.ts`). Paths under `/api/v1` come from `lib/api/v1client.ts`; unprefixed paths are the legacy document API (`lib/api.ts`, `lib/jobs.ts`).

### Shell (every signed-in route)

| Call | Query key | Kind |
|---|---|---|
| `POST /auth/refresh` | none | On load and on any 401 |
| `GET /api/v1/workspaces` | `["workspaces"]` | Query |
| `GET /api/v1/admin/llm-registry/context` | `["llm-registry","context",gen]` | Query; a 403 means "not an admin" |
| `GET /api/v1/companies/{id}` | `["company",id]` | Query, breadcrumb name |
| `POST /auth/logout` | none | Sign out, then the query cache is cleared |

### Companies

| Route | Call | Query key | Kind |
|---|---|---|---|
| `/companies` | `GET /api/v1/companies?q=` | `["companies",q]` | Query |
| | `GET /api/v1/workspaces`, `GET /api/v1/workspaces/{id}` | `["workspaces"]`, `["workspace",id]` | Query |
| | `GET /api/v1/reports/awaiting-confirmation` | `["awaiting-confirmation"]` | Query |
| | `PUT`/`DELETE /api/v1/workspaces/{wid}/companies/{cid}` | optimistic | Mutation |
| | `POST /api/v1/companies` | invalidates `["companies"]` | Mutation |
| Company layout | `GET /api/v1/companies/{id}`, `GET …/identifiers`, `GET /api/v1/extraction-schemas` | `["company",id]`, `["identifiers",id]`, `["extraction-schemas"]` | Query |
| | `PATCH /api/v1/companies/{id}` | invalidates | Mutation |
| Filings | `GET /api/v1/companies/{id}/reports` | `["company-reports",id]` | Polls every 5 s while a report is processing |
| | `POST /api/v1/companies/{id}/reports` (multipart) | invalidates | Upload |
| | `DELETE /api/v1/companies/{id}/reports/{doc}` | invalidates | Mutation |
| | `GET /documents/{doc}/stages` | `["stages",doc]` | Polls every 2 s during ingestion |
| | `PUT /api/v1/reports/{doc}/company`, `PUT …/fiscal-year` | invalidates | Mutation |
| Financials | `GET /api/v1/analytics/metrics` | `["metrics"]` | Query, 1 h stale time |
| | `GET /api/v1/companies/{id}/financial-history?concepts=&basis=` | `["history",id,concepts,basis]` | Query |
| | `POST /api/v1/analytics/compare-periods`, `…/compare-companies` | none | Mutation |
| | `GET /api/v1/evidence/{id}`, `GET /documents/{doc}/file` | `["evidence",id]` | Query, PDF fetch |
| Company research | `GET /api/v1/conversations?company_id=` | `["conversations","company",id]` | Infinite query |
| Research reports | `GET /api/v1/companies/{id}/research`, `GET`/`POST /api/v1/research-reports`, `GET …/{id}`, `GET …/{id}/export` | `["research-sessions",id]`, `["research-reports",…]`, `["research-report",id]` | Polls every 3 s while generating |
| Report viewer | `GET /documents/{doc}`, `GET /documents/{doc}/artifacts/{fog_objects,fog_mapping,fog_reason}`, `GET /documents/{doc}/file`, `GET /api/v1/reports/{doc}` | `["document",doc]`, `["artifact",doc,…]`, `["report",doc]` | Query |

### Research

| Route | Call | Query key | Kind |
|---|---|---|---|
| Both | `GET /api/v1/conversations?q=&cursor=&limit=50` | `["conversations","history",q]` | Infinite query |
| | `PATCH /api/v1/conversations/{id}` (title or `company_ids`) | sets `["conversation",id]` | Mutation |
| | `DELETE /api/v1/conversations/{id}` | invalidates | Mutation |
| | `GET /api/v1/companies/{id}` per scoped Company, `GET /api/v1/companies?q=` | `["company",id]`, `["companies","scope",q]` | Query |
| `/research` | `POST /api/v1/conversations`, then `POST …/{id}/messages` | invalidates | One mutation |
| `/research/[id]` | `GET /api/v1/conversations/{id}`, `GET …/messages` | `["conversation",id]`, `["messages",id]` | Query; messages poll every 5 s as a fallback while a run is active |
| | `GET /api/v1/conversations/{id}/events` | none | Event stream |
| | `POST …/messages` (send, retry, clarification reply) | invalidates | Mutation |
| | `POST /api/v1/agent-runs/{run}/cancel`, `…/resume`, `…/approvals/{id}` | invalidates | Mutation |
| | `GET`/`POST /api/v1/research`, `POST /api/v1/research-reports` | invalidates | "Open as research report" |
| `/research/sessions/[id]` | `GET /api/v1/research/{id}`, `…/findings`, `…/evidence`, `…/results`; `POST …/messages`; `PATCH …/{id}` | `["research-session",id]` and others | Query, mutation |

### Schemas & Extraction, Audit log, Prompts & models

| Route | Calls |
|---|---|
| `/schemas` | `GET`/`POST /api/v1/extraction-schemas`, `POST …/{id}/fork` |
| `/schemas/[id]` editor | `GET …/{id}`, `…/versions/latest`, `…/draft`; `PUT …/draft`; `POST …/draft/{validate,discard,publish}` |
| `/schemas/[id]` versions | `GET …/versions`, `…/versions/{v}`, `…/versions/{v}/diff?against=`; `POST …/versions/{v}/restore` |
| `/schemas/[id]` extraction | `POST /api/v1/extractions/plan`, `POST /api/v1/extractions`; `GET /api/v1/extractions?schema_id=` (polls 2 s); `GET …/{run}/results` (polls 4 s while live); `GET …/{run}/export`; `GET /api/v1/extractions/compare`; `POST /api/v1/extracted-values/{id}/review` |
| `/audit` | `GET /api/v1/audit-events` (infinite), `…/export`, `…/{id}`; `GET /api/v1/agent-runs/{run}`, `…/events` (stream), `…/tasks`; run cancel, resume, approvals |
| `/prompts` | `GET /api/v1/admin/llm-registry/operations`, `…/prompts/{name}`, `…/models/{op}`; draft `PUT`/`DELETE`; `POST …/models/{op}/test-call`; eval estimate, start, poll (5 s); approve; rollback |

## 5. Shared components

| File | Exports | Used by |
|---|---|---|
| `ui/Button.tsx` | `Button` (primary, secondary, ghost, danger; sm, md; busy), `buttonClass` | 33 files |
| `ui/Input.tsx` | `Input`, `Field` | 10 |
| `ui/Select.tsx` | `Select` (native `<select>`) | 9 |
| `ui/Dialog.tsx`, `ui/Drawer.tsx`, `ui/overlay.tsx` | Modal dialog, side drawer, shared focus trap | 6 and 3 |
| `ui/Tabs.tsx` | `Tabs` with arrow-key roving | 1 |
| `ui/Table.tsx` | `Table` (client sort, sticky header, text-only loading and empty rows) | 7 |
| `ui/EmptyState.tsx` | `EmptyState` | 7 |
| `ui/StatusMark.tsx` | `StatusMark`, `Badge` (run states) | 8 and 9 |
| `ui/Toast.tsx` | `ToastProvider`, `useToast` | Provider mounted; **`useToast` has no callers** |
| `ui/Skeleton.tsx` | `Skeleton`, `SkeletonText` | 6 and 2 |
| `ui/FileDrop.tsx` | `FileDrop` | 1 |
| `shell/AuthGate.tsx`, `shell/Spine.tsx`, `shell/Breadcrumbs.tsx` | App shell | Root layout |
| `shell/PageHeader.tsx` | Eyebrow, title, lede, actions | 8 |
| `shell/Panels.tsx` | Side-by-side panels that become tabs on narrow screens | 3 |
| `data/RefMark.tsx` | Page-reference mark that opens Evidence | 5 |
| `evidence/EvidencePanel.tsx` | The one Evidence panel: passage, page, region ring | 6 |
| `research/StatusMark.tsx`, `research/CitationMark.tsx` | Claim status and inline citation mark | Research screens |

**Missing primitives the brief asks for:** Search, Combobox, Tooltip, Dropdown menu, KPI card, Sparkline, Kbd, a command palette, and a DataTable with column visibility, row actions and keyboard row navigation. Breadcrumbs exist but only in the shell.

**Dead code no route reaches:** `components/viewer/ReportViewer.tsx` (with `viewer/FieldList.tsx`, `data/Value.tsx`, `lib/useJob.ts` and the `fdi.job.*` storage keys), and `components/pipeline/StageGraph.tsx`. Seventeen client functions in `lib/api*` have no caller.

## 6. Design tokens and hardcoded values

### Tokens (all in `app/globals.css`)

| Layer | Tokens | Values today |
|---|---|---|
| Surfaces | `--paper`, `--leaf`, `--leaf-2`, `--raised` (aliased `--surface-0..3`), `--scrim` | Light `#f5f5f4` / `#ffffff` / `#f0f0ef`; dark `#000000` / `#111110` / `#1a1a19` |
| Text and lines | `--ink`, `--ink-soft`, `--ink-faint`, `--rule`, `--rule-soft`, `--line-strong`, `--focus` | Pure `#000000` on light, pure `#ffffff` on dark |
| Marks | `--tether`, `--tick`, `--flag` and washes; `--pdf-mark` | All ink. No accent colour exists |
| State | `--state-{running,awaiting,failed,verified}-{fg,bg,line}` | Only "awaiting" (amber) and "failed" (red) carry hue |
| Type | `--font-display`, `--font-body`, `--font-data`; `--text-2xs…2xl` | 11, 12, 13, 15, 18, 24, 34, 52 px |
| Space | `--sp-0…16` | 4 px grid: 0, 4, 8, 12, 16, 20, 24, 32, 40, 48, 64 |
| Radius | `--radius-sm`, `--radius`, `--radius-lg` | 2, 3, 6 px |
| Elevation | `--shadow-sm/md/lg`, `--elev-0…3` | Flat by default |
| Structure | `--rail-w` 232 px, `--rail-w-collapsed` 56 px, `--chrome-h`, `--drawer-w` 440 px, `--z-*` | |

### Against the brief

| Brief | Today | Gap |
|---|---|---|
| Semantic names (`--bg`, `--surface-1/2/3`, `--text-primary`, …) | Metaphor names (`--paper`, `--ink`, `--tether`) | Rename, with temporary aliases during migration |
| Never pure `#000` or `#fff` | Both themes are built on them | New palette |
| One accent colour | None, by rule | New `--accent`; conflicts with ADR-0017 |
| `--positive`, `--negative`, `--warning`, `--verified`, `--unverified` | Only awaiting and failed have hue; verified is ink | New tokens |
| One sans (Inter or Geist), mono for identifiers only | Three families; mono is used for every figure, every label and every table header | Replace |
| Scale 12/13/14/16/20/24/32 | 11/12/13/15/18/24/34/52 | Replace |
| Sentence-case labels | `.eyebrow` (mono, uppercase, tracked) is used in 70 places; table headers and seven other CSS rules are also mono uppercase | Remove from all but rare spots |
| 120–200 ms motion, reduced-motion respected | 120 ms transitions on buttons; one `prefers-reduced-motion` block | Extend |

### Hardcoded values

- **Colours:** none outside the token blocks. `test/design-system.test.ts` fails the build on any literal colour or raw font size in `app/` or `components/`.
- **Spacing and size:** 41 inline styles use literal `rem`, `px` or `ch` values (`maxWidth: "72rem"`, `flex: "1 1 20rem"`, `marginTop: 2`). The stylesheet has 56 raw `px` values outside the token blocks.
- **Inline styles:** 663 `style={{…}}` objects. They use tokens, but they make density inconsistent because each screen sets its own padding and font size.
- **Font weights:** a few literal `fontWeight: 600` / `500` in components.

## 7. Guardrails the redesign will collide with

These are deliberate, documented and tested. Each needs an explicit decision, which the plan lists.

| Guardrail | Where it is enforced | What the brief changes |
|---|---|---|
| `--tether` means provenance only; no accent colour for interaction | ADR-0017, `test/design-system.test.ts`, `test/contrast.test.ts` | Introduces one accent for interactive elements |
| Hue only on states that ask the analyst to act | ADR-0017 | Adds verified, unverified, positive, negative |
| Exactly four navigation sections, in a fixed order | ADR-0017, `components/shell/Spine.test.tsx`, `lib/navigation.test.ts` | Three groups; theme toggle moves into the user menu |
| Workspaces filter the Companies list and never gate anything | ADR-0014, ADR-0017 | A workspace switcher at the top of the sidebar must stay a filter |
| Only a stored, verified answer is drawn as fact; streamed text carries no marks | ADR-0012, ADR-0019 | No conflict, but the new thread must keep this |
| Prompts & models is visible to admins only | `lib/llmRegistry.ts` | The brief lists it as an ordinary group; it must stay gated |
| Both themes pass WCAG AA, checked from the stylesheet | `test/contrast.test.ts` | Keep the test, point it at the new tokens |

About 30 of the 58 test files find elements by visible label or accessible name ("Find a Company", navigation "Sections", "Company sections"). The three Playwright workflows do the same. A redesign will change many of these strings, so tests must be updated alongside each screen.

## 8. Data the brief needs, checked against the API

| Brief item | Available? | Detail |
|---|---|---|
| Sector, filings count, latest FY, last activity on the Companies list | Yes | `CompanySummaryOut` |
| Ticker and exchange (NSE, BSE, ISIN) on the list | Partly | Only from `GET /companies/{id}/identifiers`, one call per Company |
| Extraction status per Company | No | Only per report (`processing_status`, `stages_done`, `stages_total`, `failed_stage`) |
| Workspace per Company on the list | Partly | Membership comes from `GET /workspaces/{id}`, one call per workspace |
| Summary strip: Companies, total filings, last activity | Yes | Derived from the list |
| Summary strip: filings pending extraction | No | Needs every Company's reports |
| Revenue, PAT, margins by fiscal year | Yes | `GET /companies/{id}/financial-history`, `GET /analytics/metrics` (includes EBITDA margin) |
| EBITDA as a value by year | Unverified | The backend composes EBITDA for the margin metric; whether the value itself is exposed needs a live check |
| Report pages | Yes | `ReportOut.page_count` |
| Extraction coverage % per report | Partly | Ingestion progress (`stages_done / stages_total`) exists; coverage of an extraction schema is per run, not per report |
| Company activity feed | Yes | `GET /companies/{id}/changes` exists and has no client function yet |
| Every figure links to Evidence | Yes | `FactOut.selected` and `evidence_ids`; `GET /evidence/{id}` returns page, passage and regions |
| Conversation rename and delete | Yes | In use today |
| Conversation pin | No | No field |
| Readable conversation titles | Partly | Titles come from the backend. The cryptic ones in the screenshots (`L7 US-AMB-002 live-202…`) were created by the L7 user-simulation runs, which set their own titles |
| Company chip on a conversation | Yes | `company_ids` |
| Scope by Company | Yes | `company_ids` on the conversation |
| Scope by fiscal year and basis | Yes | `MessageIn.context.fiscal_years` and `basis`; unused today |
| Scope by specific report | No | No field |
| Visible plan with live status | Yes | Already built (`ActivityBlock`, `lib/activity.ts`) |
| Citation at document, page, passage, table cell | Yes | Citation carries `page`, `bounding_regions`, `row_label`, `column_header`, `section` |
| Verified and "could not verify" separation | Yes | `claims[].status`, `not_verified[]` with reasons |
| Comparison as a table or chart | Partly | Claims carry `kind`, `value`, `unit`, `fiscal_year`, `basis`, `company_id`, `concept`; a table can be built from them when an answer has comparable figure claims |
| Copy, export | Yes | Client-side from the stored message and its claims |
| Regenerate | Partly | No endpoint; today's "Retry" posts the same question again |
| Feedback on an answer | No | No endpoint |
| Extraction run retry | Yes | `POST /extractions/{run}/retry` exists and has no client function yet |
| Audit diff | Yes | Derived client-side from `details`; schema publishes use the versions diff endpoint |
| Prompt version history, model test | Yes | History, rollback, eval and `models/{op}/test-call` |
| Prompt "test" against sample input | No | Only the eval run exists |
| Crore / Lakh / Million toggle | Partly | Facts carry a typed `unit` and a normalised value, so they can be rescaled. Claim values are strings as printed in the source |

## 9. Baseline health

| Check | Result here | Note |
|---|---|---|
| `eslint` | Passes | |
| `tsc --noEmit` | 4 errors | All "cannot find `@playwright/test`": the package is in `package.json` but not installed in this clone |
| `vitest run` | 216 pass, 253 fail | Every failure is React's "Invalid hook call": two copies of React are installed. `pnpm` is also not on the shell `PATH` here, and Node is 21.4 |
| Running stack | Up | The `fdi` compose stack, including the frontend on port 3000, has been up for 10 hours |

The failures come from this clone's `node_modules`, not from the code. The plan starts with a clean install in a separate worktree and a confirmed green baseline before any change.

## 10. UX problems

### From the brief (confirmed in code)

| Problem | Cause |
|---|---|
| Sector and Workspaces columns show "—" on every row | Columns are fixed. Sector is simply empty in the data. The Workspaces cell prints "—" whenever no workspace exists (`app/companies/page.tsx:235`) |
| No ticker, extraction status or row preview | Not in the list payload; no preview component exists |
| Four rows on an empty page, no summary | No summary strip; content is capped at `72rem` under a tall header |
| Sidebar wide for five items | Fixed 232 px rail |
| "Account" clipped over the avatar | The user-menu button reuses the nav link's glyph-plus-label layout at `btn-sm` size |
| "Light mode" sits as a nav item | `ThemeToggle` is a sibling of the user menu in the sidebar foot |
| No workspace context | The switcher renders only when a workspace exists, and only reflects state on `/companies` |
| Cryptic, near-duplicate conversation titles | Single-line links with no company, no time and no tooltip; test-run conversations are mixed in |
| Research empty state is a dashed box in empty space | `EmptyState` above a starter list, with the composer docked at the bottom of the viewport |
| Scope selector easy to miss | A ghost button labelled "◎ All companies" inside the composer footer |
| No visible home for Evidence | The side panel exists only after a citation is clicked; nothing shows it is there |
| Mono uppercase labels everywhere | `.eyebrow` ×70, mono table headers, `.data` on 136 elements |
| Weak contrast | Passes AA numerically, but secondary text is `#a3a39e` and `#8a8a86` at 11–12 px on pure black |
| No loading, empty or error states | See below |
| No keyboard flow | No global shortcuts of any kind |

### Found during the audit

1. **Loading states are text.** `Table` prints "Loading…" in a row. Headers print "…" for a name that has not loaded. Only six components use `Skeleton`.
2. **Errors are bare paragraphs with no retry.** Forty components render `role="alert"` text; two offer a retry. There is no route-level error boundary and no 404 page.
3. **Toasts are wired but never used.** Mutations give no confirmation (create company, rename, delete, review).
4. **Menus are not keyboard-navigable.** The user menu and the filing row menu open and close, but arrow keys do nothing.
5. **Company identity is flattened.** NSE code, BSE code, ISIN and aliases are joined into one "Also known as" string; the type is discarded.
6. **Financials makes the analyst build the table.** It opens with a concept picker and raw taxonomy codes (`RFOGRS`) under each label. There is no overview, no year-on-year change and no chart.
7. **Verified claims are hidden.** They sit inside a closed `<details>` ("What FDI verified (n)"), so the product's central promise is one click away from every answer.
8. **Citation marks are small superscripts**, not chips with the figure, so figures and their sources read as separate things.
9. **Evidence navigation is three wide buttons** ("Previous page", "Next page", "Back to p12") and a clipped six-line quote.
10. **The Prompts & models page is one long scroll.** Editor, model, eval and history stack vertically under the list.
11. **Density differs per screen.** Each page sets its own padding and maximum width (`72rem`, `80rem`, none).
12. **Search state is not shareable.** `?q=` on Companies is read once and never written back.
13. **A `?confirm=` param stays in the URL** after the confirmation is done.
14. **The workspace id is not URL-encoded** in the sidebar switcher (`components/shell/Spine.tsx:97`).
15. **Dates are absolute only**; there are no relative times.
16. **There is no number-format setting.** Figures use Indian grouping with two forced decimals and no currency symbol or unit toggle.
17. **The sidebar's collapse state can flash on load**, because no pre-paint script applies it (the theme has one).
18. **Narrow screens were designed for a phone** (the sidebar becomes a top bar under 768 px), but the brief's floor is 1024 px, so that work can be simplified.
