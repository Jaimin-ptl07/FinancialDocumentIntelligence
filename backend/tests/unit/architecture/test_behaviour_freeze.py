"""Freeze of the observable surface (modular-monolith restructure, Task 1).

Six characterization tests: the HTTP route table (in registration order), the
full OpenAPI document, the ORM metadata, the stage registry, the Celery task
names and the console scripts. Each compares the live value with a JSON
snapshot under `snapshots/`. A restructure that moves code must leave every one
of them unchanged; only `ENTRY` (where the public names live) may be edited.

Regenerate ONLY in the task that creates them:
    FDI_FREEZE_UPDATE=1 uv run pytest tests/unit/architecture -q
"""

import importlib
import json
import os
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from fdi.platform.config import get_settings
from tests.conftest import TEST_SIGNING_SECRET

# Public entry points, as "module:attr". Later tasks move code and edit ONLY
# these strings.
ENTRY = {
    "api_app": "fdi.api.app:app",
    "celery_app": "fdi.workers.app:app",
    "orm_base": "fdi.platform.db.models:Base",
    "stage_registry": "fdi.pipeline.registry:REGISTRY",
    # Importing these registers things: the built-in stages, the Celery tasks.
    "stages_package": "fdi.pipeline.stages",
    "worker_tasks": "fdi.workers.tasks",
}

HERE = Path(__file__).resolve().parent
SNAPSHOTS = HERE / "snapshots"
PYPROJECT = HERE.parents[2] / "pyproject.toml"
UPDATE = os.environ.get("FDI_FREEZE_UPDATE") == "1"


def _load(name: str) -> Any:
    module, _, attr = ENTRY[name].partition(":")
    mod = importlib.import_module(module)
    return getattr(mod, attr) if attr else mod


def _resolve(target: str) -> Any:
    module, _, attr = target.partition(":")
    return getattr(importlib.import_module(module), attr)


def _dump(value: Any) -> str:
    return json.dumps(value, indent=2, sort_keys=True, default=str) + "\n"


def _check(name: str, live: Any) -> None:
    path = SNAPSHOTS / name
    text = _dump(live)
    if UPDATE:
        path.write_text(text, encoding="utf-8", newline="\n")
        return
    assert path.is_file(), f"missing snapshot {path}; run with FDI_FREEZE_UPDATE=1"
    frozen = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    assert json.loads(frozen) == json.loads(text), (
        f"{name} changed: the restructure must not alter observable behaviour"
    )
    assert frozen == text


@pytest.fixture
def app_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """The settings `create_app()` needs at import (it runs at module import)."""
    for key, value in {
        "FDI_DATABASE_URL": "postgresql+asyncpg://u:p@h:5432/db",
        "FDI_BROKER_URL": "amqp://guest:guest@h:5672/%2F",
        "FDI_RESULT_BACKEND": "redis://h:6379/0",
        "FDI_S3_ENDPOINT": "h:9000",
        "FDI_S3_ACCESS_KEY": "ak",
        "FDI_S3_SECRET_KEY": "sk",
        "FDI_AUTH_SECRET": TEST_SIGNING_SECRET,
    }.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()


def _flatten(routes: Any, prefix: str = "", gates: tuple[str, ...] = ()) -> list[list[Any]]:
    """Routes in registration order. FastAPI >= 0.139 keeps `include_router`
    lazy (`_IncludedRouter`), so walk those, accumulating the include prefix and
    the include-level dependencies (the auth gate rides the include)."""
    rows: list[list[Any]] = []
    for r in routes:
        original = getattr(r, "original_router", None)
        if original is not None:
            ctx = r.include_context
            deps = tuple(
                getattr(d.dependency, "__name__", repr(d.dependency)) for d in ctx.dependencies
            )
            rows += _flatten(original.routes, prefix + ctx.prefix, gates + deps)
            continue
        model = getattr(r, "response_model", None)
        rows.append(
            [
                sorted(getattr(r, "methods", None) or []),
                prefix + getattr(r, "path", ""),
                getattr(r, "name", ""),
                getattr(r, "operation_id", None) or getattr(r, "unique_id", ""),
                str(model).replace("<class '", "").replace("'>", "")
                if model is not None
                else "None",
                list(gates),
            ]
        )
    return rows


def test_route_table_is_unchanged(app_env: None) -> None:
    app = _load("api_app")
    rows = _flatten(app.routes)
    assert len(rows) > 100  # guards against a vacuous snapshot
    _check("routes.json", rows)


def test_full_openapi_is_unchanged(app_env: None) -> None:
    app = _load("api_app")
    app.openapi_schema = None
    _check("openapi_full.json", app.openapi())


def test_orm_metadata_is_unchanged(app_env: None) -> None:
    _load("api_app")
    _load("worker_tasks")
    base = _load("orm_base")
    out: dict[str, Any] = {}
    for name in sorted(base.metadata.tables):
        t = base.metadata.tables[name]
        out[name] = {
            "columns": [
                [
                    c.name,
                    str(c.type),
                    bool(c.nullable),
                    bool(c.primary_key),
                    str(c.server_default.arg) if c.server_default is not None else None,
                ]
                for c in t.columns
            ],
            "indexes": sorted(
                ([i.name, [c.name for c in i.columns], bool(i.unique)] for i in t.indexes), key=repr
            ),
            "constraints": sorted(
                (
                    [
                        type(c).__name__,
                        c.name,
                        sorted(col.name for col in getattr(c, "columns", [])),
                        sorted(
                            fk.target_fullname
                            for fk in getattr(c, "elements", [])
                            if hasattr(fk, "target_fullname")
                        ),
                    ]
                    for c in t.constraints
                ),
                key=repr,
            ),
        }
    _check("metadata.json", out)


def test_stage_registry_is_unchanged() -> None:
    _load("stages_package")
    registry = _load("stage_registry")
    stages = registry.all()
    _check("stages.json", {name: sorted(stages[name].deps) for name in sorted(stages)})


def test_celery_task_names_are_unchanged(app_env: None) -> None:
    _load("worker_tasks")
    celery_app = _load("celery_app")
    _check("celery_tasks.json", sorted(n for n in celery_app.tasks if n.startswith("fdi.")))


def test_console_scripts_resolve(app_env: None) -> None:
    scripts: dict[str, str] = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["project"][
        "scripts"
    ]
    resolve: Callable[[str], Any] = _resolve
    for name, target in scripts.items():
        assert callable(resolve(target)), f"{name} -> {target} is not callable"
    _check("console_scripts.json", sorted(scripts))
