# FinancialDocumentIntelligence

## Agent skills

### Issue tracker

Issues are tracked in GitHub Issues via the `gh` CLI. See `docs/agents/issue-tracker.md`.

### Domain docs

Single-context: one `CONTEXT.md` and `docs/adr/` at the repo root. See `docs/agents/domain.md`.

## Backend layout

The backend (`backend/src/fdi`) is a modular monolith packaged by business module (ADR-0027): `fdi/modules/<module>/` per capability, entrypoints (`main.py`, `lifespan.py`, `api/`, `workers/`, `cli/`) above, `infrastructure/`, `observability/`, `core/` and `shared/` below. Import rules live in `backend/.importlinter`. Before changing structure or tracing a flow, read `docs/architecture/modular-monolith.md` (it includes the agentic research trace and how to add a module, route, stage or CLI).
