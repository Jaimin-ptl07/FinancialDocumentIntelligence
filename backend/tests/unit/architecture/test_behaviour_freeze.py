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
import re
import tomllib
from collections.abc import Callable, Iterator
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
    "orm_base": "fdi.infrastructure.db.models_registry:Base",
    "stage_registry": "fdi.modules.documents.pipeline.registry:REGISTRY",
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


# Endpoint docstrings in the OpenAPI document mention module paths; the codemod
# rewrites those on a legitimate move, so compare them masked.
_MODULE_TOKEN = re.compile(r"\bfdi(?:\.[A-Za-z_]\w*)+")


def _dump(value: Any) -> str:
    return json.dumps(value, indent=2, sort_keys=True, default=str) + "\n"


def _check(name: str, live: Any, *, mask_modules: bool = False) -> None:
    path = SNAPSHOTS / name
    text = _dump(live)
    if mask_modules:
        text = _MODULE_TOKEN.sub("fdi.<module>", text)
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
def app_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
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
    yield
    get_settings.cache_clear()


_MODULE_PREFIX = re.compile(r"\b(?:[A-Za-z_]\w*\.)+([A-Za-z_]\w*)")


def _bare(value: object) -> str:
    """A type/annotation rendered without module paths, so moving a class
    between modules does not change a snapshot."""
    text = str(value).replace("<class '", "").replace("'>", "")
    return _MODULE_PREFIX.sub(r"\1", text)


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
                _bare(model) if model is not None else "None",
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
    _check("openapi_full.json", app.openapi(), mask_modules=True)


def _py_default(d: Any) -> Any:
    """A Python-side default/onupdate without addresses or module paths."""
    if d is None:
        return None
    arg = getattr(d, "arg", None)
    if callable(arg):
        return "callable:" + getattr(arg, "__name__", type(arg).__name__)
    # SQL expressions (func.now()) repr with an address; their SQL text is stable.
    return str(arg) if hasattr(arg, "compile") else repr(arg)


def _constraint(c: Any) -> list[Any]:
    row: list[Any] = [
        type(c).__name__,
        c.name,
        sorted(col.name for col in getattr(c, "columns", [])),
    ]
    if hasattr(c, "sqltext"):  # CheckConstraint
        row.append(str(c.sqltext))
    elements = getattr(c, "elements", None)
    if elements is not None and hasattr(c, "ondelete"):  # ForeignKeyConstraint
        row.append(
            [
                sorted(fk.target_fullname for fk in elements),
                c.ondelete,
                c.onupdate,
                c.deferrable,
                c.initially,
            ]
        )
    return row


def _index(i: Any) -> list[Any]:
    return [
        i.name,
        [str(e) for e in i.expressions],
        bool(i.unique),
        json.dumps({k: str(v) for k, v in sorted(i.dialect_kwargs.items())}, sort_keys=True),
    ]


def _mappers(base: Any) -> list[Any]:
    rows: list[Any] = []
    for m in base.registry.mappers:
        for rel in m.relationships:
            sec = rel.secondary
            rows.append(
                [
                    m.class_.__name__,
                    rel.key,
                    rel.mapper.class_.__name__,
                    rel.back_populates,
                    str(rel.cascade),
                    bool(rel.uselist),
                    getattr(sec, "name", None) if sec is not None else None,
                ]
            )
    return sorted(rows, key=repr)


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
                    _py_default(c.default),
                    _py_default(c.onupdate),
                ]
                for c in t.columns
            ],
            "indexes": sorted((_index(i) for i in t.indexes), key=repr),
            "constraints": sorted((_constraint(c) for c in t.constraints), key=repr),
        }
    _check("metadata.json", {"tables": out, "relationships": _mappers(base)})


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
