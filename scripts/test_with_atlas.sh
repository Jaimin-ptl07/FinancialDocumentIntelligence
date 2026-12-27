#!/usr/bin/env bash
# The correction tests (ADR-0029) against a real Atlas server and worker.
# Usage: ATLAS_DATABASE_URL=<empty database for Atlas> scripts/test_with_atlas.sh <Atlas checkout>
set -euo pipefail
here=$(cd "$(dirname "$0")/.." && pwd)
atlas=$(cd "$1" && pwd)
: "${ATLAS_DATABASE_URL:?set it to a database made for this test}"
(cd "$atlas/server" && uv run --locked alembic upgrade head)

run_tests() {
  # with-atlas.sh names the operator after the project it made.
  local project=${ATLAS_TEST_OPERATOR_EMAIL#operator-}
  (cd "$ATLAS_CHECKOUT/server" && uv run --locked python -m app.admin create-agent "${project%@*}" fdi)
  cd "$PILOT_CHECKOUT/backend"
  uv run pytest tests/integration/extraction/test_corrections_api.py -v ${PYTEST_ARGS:-}
}
export -f run_tests
export ATLAS_CHECKOUT=$atlas PILOT_CHECKOUT=$here
"$atlas/scripts/with-atlas.sh" bash -c run_tests
