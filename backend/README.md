# backend

Python backend for the Financial Document Intelligence ingestion platform (`fdi`).

Source lives under `src/fdi`; tests live under `tests/` (`unit`, `integration`,
`contract`, `e2e`).

## Architecture

The backend is a modular monolith packaged by business module (ADR-0027). Read
[`docs/architecture/modular-monolith.md`](../docs/architecture/modular-monolith.md)
for the tree, the import rules, where each capability lives, and the agentic
research flow traced file by file.

```
src/fdi/
├── main.py, lifespan.py   the FastAPI app and its composition root
├── cli/                   console-script roots
├── api/                   route registration (router.py) and app-level routers
├── workers/               Celery app, tasks and process-wide registries
├── modules/               identity, audit, llmops, usage, jobs, documents,
│                          companies, facts, retrieval, extraction, agents,
│                          research, evaluation (each: domain/, service(s),
│                          repository, models, schemas, router(s), ...)
├── infrastructure/        shared adapters: db, storage, broker, llm, ocr, embeddings
├── observability/         tracing, sentry, langfuse, correlation
├── core/                  config, logging, security
└── shared/                tiny pure kernel
```

Modules import each other only downward in a fixed order and only through
`fdi.modules.<m>` or `fdi.modules.<m>.domain`; `lint-imports` enforces it.

## Setup

```powershell
uv sync --project backend
```

## Quality gates

Run from the repo root:

```powershell
uv run --directory backend ruff check .
uv run --directory backend mypy --strict src
uv run --directory backend lint-imports --config .importlinter
uv run --directory backend pytest -q
```

Run `lint-imports` with stdout going to the console: on Windows it exits 1
under a cp1252 redirect even when every contract is kept.

`pytest -q` runs the whole suite — including the `e2e` round-trip tests, which
silently **skip** unless the stack is up (`docker compose --profile core up -d`).
For the fast inner loop, deselect both the container and stack tests:

```powershell
uv run --directory backend pytest -m "not integration and not e2e" -q
```

That form touches no network and shows no misleading "skipped" e2e lines — the
reachability probe lives in a fixture, so deselecting `e2e` never opens a socket.

### Why `--directory` and not `--project`

`--project` picks the venv but leaves the working directory alone, and pytest and mypy
discover their config from the filesystem rather than from uv. Run from the repo root,
`--project` silently discards everything in `pyproject.toml`: pytest's rootdir misdetects
and `asyncio_mode` falls back to `STRICT` (so every unmarked `async def` test fails with
"async def functions are not natively supported"), and mypy never loads `[tool.mypy]` at
all — its config search is cwd-only — so `ignore_missing_imports` and `strict` are both
dead. `--directory` sets the cwd, so every tool finds the config. Don't "simplify" it back.
