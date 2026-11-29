"""The `/api/v1` OpenAPI document, built offline (S9, #38).

The running app serves no `/openapi.json` (see `fdi.api.app.create_app`: an
anonymous route inventory is reconnaissance the auth gate exists to
prevent). The frontend still needs the shapes, so the document is built here
from `v1_router` alone -- no settings, no database -- and committed beside
the frontend's generated types (`frontend/lib/api/v1-openapi.json`).
`tests/unit/test_v1_openapi_snapshot.py` fails when the committed copy is
stale, so a backend shape change cannot land without the frontend seeing it.

    python -m fdi.api.v1.openapi > ../frontend/lib/api/v1-openapi.json
"""

from __future__ import annotations

import json
import sys

from fastapi import FastAPI
from fastapi.openapi.utils import get_openapi

from fdi.api.v1 import v1_router

TITLE = "Financial Document Intelligence /api/v1"
VERSION = "1"


def v1_openapi() -> dict[str, object]:
    """The OpenAPI document of every `/api/v1` route."""
    app = FastAPI()
    app.include_router(v1_router)
    return get_openapi(title=TITLE, version=VERSION, routes=app.routes)


def render() -> str:
    """The document exactly as committed: sorted keys, two-space indent,
    trailing newline -- stable across runs, so a diff is a real change."""
    return json.dumps(v1_openapi(), indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    sys.stdout.write(render())


if __name__ == "__main__":
    main()
