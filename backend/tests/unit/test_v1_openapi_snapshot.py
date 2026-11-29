"""The frontend's committed `/api/v1` OpenAPI document matches the backend
(S9, #38): a shape change must regenerate the frontend types in the same
change, or this fails.

Regenerate with (from backend/):

    python -m fdi.api.v1.openapi > ../frontend/lib/api/v1-openapi.json
    cd ../frontend && pnpm run gen:api
"""

from pathlib import Path

from fdi.api.v1.openapi import render

SNAPSHOT = Path(__file__).resolve().parents[3] / "frontend" / "lib" / "api" / "v1-openapi.json"


def test_the_frontend_openapi_snapshot_is_current() -> None:
    assert SNAPSHOT.is_file(), f"missing {SNAPSHOT}"
    committed = SNAPSHOT.read_text(encoding="utf-8").replace("\r\n", "\n")
    assert committed == render(), (
        "frontend/lib/api/v1-openapi.json is stale: run "
        "`python -m fdi.api.v1.openapi > ../frontend/lib/api/v1-openapi.json` "
        "from backend/, then `pnpm run gen:api` in frontend/")


def test_every_v1_response_has_a_schema() -> None:
    """Routes that answer a page OR a stream still declare the page's model,
    so the frontend never hand-types a v1 body."""
    import json

    doc = json.loads(render())
    untyped = []
    for path, ops in doc["paths"].items():
        for method, op in ops.items():
            ok = op.get("responses", {})
            body = next((ok[c] for c in ("200", "201", "202") if c in ok), None)
            if body is None:
                continue  # 204: nothing to type
            if not body.get("content", {}).get("application/json", {}).get("schema"):
                untyped.append(f"{method.upper()} {path}")
    allowed = {
        "GET /api/v1/extractions/{run_id}/reports/{doc_id}/record",  # a scoring dump
        "GET /api/v1/extractions/{run_id}/export",  # a file: CSV or XLSX (#87)
    }
    assert set(untyped) <= allowed, sorted(set(untyped) - allowed)
