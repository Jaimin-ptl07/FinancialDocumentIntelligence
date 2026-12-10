#!/usr/bin/env bash
# The restructure gate. Run from anywhere; it cd's to backend/.
# No `ruff format --check` (fails at baseline; CI runs only `ruff check .`).
set -euo pipefail
cd "$(dirname "$0")/../.."
unset VIRTUAL_ENV  # a borrowed venv from another worktree would import ITS fdi

uv run python -c "import fdi; print('fdi from', fdi.__file__)"
uv run ruff check .
uv run mypy --strict src
# Unredirected-safe: lint-imports exits 1 under cp1252 stdout otherwise.
PYTHONUTF8=1 PYTHONIOENCODING=utf-8 uv run lint-imports --config .importlinter
uv run pytest tests/unit -q
uv run pytest tests/unit/architecture -q   # the behaviour-freeze tests
uv run pytest tools/restructure -q         # the move tool's own tests
echo "GATE GREEN"
