---
status: accepted
---

# A Company-centric frontend: live events over fetch, and types generated from the backend

S9 (#38) puts the agent system on screen: Companies as the entry point, the AI research workspace with its live execution timeline, the extraction workspace, analytics inside a Company, Research reports and agent activity. Three decisions shape it.

> **Partly superseded by [ADR-0017](0017-four-section-navigation-and-design-system-v2.md) (#82):** its navigation -- the routes, the operator views, and the global Quality and Costing pages -- gives way to four sections, and its Monochrome Ledger tokens grow into design system v2. The live-events, generated-types, Evidence-panel and narrow-screen decisions stand.

## Decisions

- **Live events are read with `fetch`, not the browser's `EventSource`.**
  - `EventSource` cannot send an `Authorization` header. The access token lives only in memory (ADR-0002), and API routes carry no session cookie, so a native `EventSource` would be refused. That is #70's finding.
  - `frontend/lib/sse.ts` reads `text/event-stream` with `authorizedFetch`: bearer attached, one silent refresh on a 401. It parses events per the WHATWG format: split chunks and CRLF, comments, multi-line data, `retry:`.
  - **Resume.** On a dropped connection the client reconnects with `Last-Event-ID` set to the last id it delivered, so S6/S7's endpoints resume exactly after it. An id seen before is dropped, so nothing is shown twice.
  - **Telling an early close from the end.** A closed stream is followed by one page request (`?after=`). It tells "the run finished" from "a proxy closed the stream early".
  - **Polling fallback.** After three failed stream attempts (a buffering proxy, a network that drops long responses) the client polls the event-page endpoint from the same cursor.
  - **No hammering.** A 4xx is a settled answer, so the feed stops instead of retrying.
- **`/api/v1` types are generated, and drift fails CI on both sides.**
  - The running API serves no `/openapi.json` (an anonymous route inventory is reconnaissance). `fdi.api.v1.openapi` therefore builds the document offline from `v1_router`, with no settings and no database.
  - The document is committed as `frontend/lib/api/v1-openapi.json`, and `openapi-typescript` generates `frontend/lib/api/v1.d.ts` from it (`pnpm run gen:api`).
  - **Backend side.** `tests/unit/test_v1_openapi_snapshot.py` fails when the committed JSON is stale. It also fails when a v1 route answers without a declared body model, so routes that serve a page or a stream now declare the page's model.
  - **Frontend side.** `pnpm run check:api` (in CI) fails when `v1.d.ts` is not what the JSON generates.
  - **JSON documents.** A few v1 bodies carry JSON the backend types as `dict`: a Claim, a citation, a bounding region, a report body. Their shapes are written out once in `lib/api/schema.ts` beside the backend function that produces them, and read defensively.
- **Companies are the entry point; the document screens stay as operator views.**
  - **Routes.** `/` redirects to `/companies`. A Company has Overview, Reports, Financial data, Extraction, Research and Research reports. `/research/[conversationId]`, `/research/sessions/[sessionId]`, `/schemas/[schemaId]` and `/activity` complete the set.
  - **Workspaces** filter the Companies list from the navigation. They never gate it.
  - **Old routes.** `/documents/[docId]` redirects to its Report under its Company once it is filed, and stays usable otherwise. The filings ledger moved to `/documents`.
  - **Analytics** live inside a Company's Financial data. The global Quality and Costing pages remain as operator views.
  - **One Evidence panel.** Research answers, extraction review, financial history, Research-report preview and run detail all open Evidence in it (`components/evidence/EvidencePanel`). It inspects an Evidence id and draws its page and regions with the existing PDF canvas and region ring.
  - **Narrow screens.** Three panels side by side at >= 1280px. Below that the panels become an ARIA tablist rather than overflowing.

## Design system

Monochrome Ledger tokens only, enforced by `frontend/test/design-system.test.ts`:

- **No literal colours** (`#…`, `rgb()`, `hsl()`) and **no raw font sizes** in any component or page.
- **`var(--tether)` only in the provenance elements:** the reference marks, the Evidence panel and the PDF canvas.
- **Claim status** is carried by the ledger's marks, never a hue: verified is the tick (weight + ✓), not verified / inconclusive is the flag (dotted underline), contradicted is struck ink.
- **Unverified Claims** are listed in their own labelled block, never inline as fact.
- **The live timeline appends without animation.** The tether remains the only orchestrated motion.

## Considered Options

- **`EventSource` with a cookie** (the spec's first wording). It would need API routes to accept a cookie session, which reopens CSRF for every route ADR-0002 closed. Rejected.
- **`EventSource` with the token in the query string.** It leaks the bearer into proxy and access logs. Rejected.
- **Serving `/openapi.json` behind the auth gate and generating types from the running API.** Builds would then need a running, authenticated backend. The committed snapshot plus a two-sided drift check gives the same guarantee offline.

## Consequences

- **A live stream survives a reload and a drop.** A reload replays the run's events from the start, which is cheap (a page of flat scalar payloads) and redraws the same timeline. A drop resumes from the last id held.
- **A backend shape change regenerates the frontend types in the same change**, or CI fails.
- **End-to-end tests run the three workflows against a running stack.** They are in `frontend/e2e/` (Playwright), opt-in via `E2E_BASE_URL`/`E2E_EMAIL`/`E2E_PASSWORD`, and spend real Azure calls, so CI does not run them.
