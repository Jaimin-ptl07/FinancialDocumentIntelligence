# frontend

The web app for Financial Document Intelligence. It runs on Next.js 16 (App Router), React 19, TypeScript, Tailwind CSS 4 and TanStack Query 5, and uses pdf.js to show the source page behind every figure.

The full code-level reference is [`docs/technical/06-frontend.md`](../docs/technical/06-frontend.md). For running the whole stack, see the [root README](../README.md).

## Screens

The app has exactly four sections (ADR-0017), plus one admin-only screen.

| Section | Route | What it's for |
|---|---|---|
| **Companies** | `/companies`, `/companies/[id]` | Create and search Companies (by name, alias, ticker or CIN). A Company has three tabs:<br>• *Filings*: grouped by Fiscal year; this is where you upload Reports.<br>• *Financials*: Financial facts by year, with restatements marked, each figure one click from its page, and Metrics.<br>• *Research*: that Company's research Conversations, plus its Research reports, which you can preview and download as Markdown or HTML. |
| **Research** | `/research`, `/research/[conversationId]`, `/research/sessions/[id]` | A chat with the research agent:<br>• history on the left;<br>• the thread in the middle, with the agent's activity shown inline;<br>• Evidence and reports in a right-hand panel.<br>A Conversation can span several Companies. |
| **Schemas & Extraction** | `/schemas`, `/schemas/[id]` | The FDI system schema (read-only) and user schemas, with Fork. Each schema has three tabs:<br>• *Editor*: change the draft.<br>• *Versions*: history with change notes.<br>• *Extraction*: run it across Reports, including draft dry runs; review values; export CSV or XLSX. |
| **Audit log** | `/audit`, `/audit?run=<id>` | Who did what, and when. `?run=` opens an Agent run's detail drawer. |
| **Prompts & models** (admin) | `/prompts` | The LLM registry: the live prompt and model for each Operation, draft editing, the eval and approval gate, and version history with rollback. |

- `/login` is the only public page. There is no sign-up: accounts are created with `fdi-admin` (see the root README).
- Routes from older versions of the app redirect to their new place (`next.config.ts`).
- There is no Quality or Costing screen.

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

The design system is **Monochrome Ledger v2**. Its tokens live in `app/globals.css`.

Two rules matter:
1. **`--tether` means provenance only.** It marks a figure that links to its source. It is never a button, link, accent or focus ring; the focus ring uses `--focus`.
2. **Colour is used only for state** (running, awaiting, failed, verified), and always together with a glyph and a word.

Both themes are contrast-tested (`test/contrast.test.ts`). `extend-DESIGN.md` is an external reference that inspired the look; it is not FDI's spec.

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
| `pnpm test` | Vitest (jsdom, Testing Library, msw). Tests sit next to the code as `*.test.ts(x)`. In CI: `pnpm exec vitest run`. |
| `pnpm gen:api` | regenerate `lib/api/v1.d.ts` from the snapshot |
| `pnpm check:api` | fail if `v1.d.ts` is out of date with the snapshot |
| `pnpm e2e` | Playwright workflows in `e2e/` (extraction, investigation, comparison) |

CI runs lint, typecheck, `check:api`, vitest and build.

The Playwright e2e suite is opt-in and not run in CI:
- It skips unless `E2E_BASE_URL`, `E2E_EMAIL` and `E2E_PASSWORD` are set.
- It needs the full stack running.
- It makes real Azure calls, so it spends money.
