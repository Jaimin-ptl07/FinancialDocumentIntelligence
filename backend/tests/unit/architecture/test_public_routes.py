"""The access-token gate covers every route except the five public ones.

`require_access_token` reads `request.headers`, so it leaves no trace in the
OpenAPI document and the freeze snapshots cannot see it. The gate rides each
`include_router` in `fdi.api.router.include_routers`, one include per router, so
a router included without it would silently become public. This pins the public
set: login, refresh, logout and the two health probes."""

from collections.abc import Callable, Iterator
from typing import Any

import pytest
from fastapi.dependencies.models import Dependant
from fastapi.routing import iter_route_contexts

from fdi.core.config import get_settings
from fdi.modules.identity import require_access_token
from fdi.modules.identity.dependencies import require_admin
from tests.conftest import TEST_SIGNING_SECRET

PUBLIC = {
    ("POST", "/auth/login"),
    ("POST", "/auth/refresh"),
    ("POST", "/auth/logout"),
    ("GET", "/health"),
    ("GET", "/ready"),
}

# They start a step by its name, which may cost money: no quota, and nobody is asked
# whether the cost is accepted.
STARTS_A_STEP = {
    ("POST", "/docs/{doc_id}/reprocess"),
    ("POST", "/documents/{doc_id}/ocr"),
    ("POST", "/documents/{doc_id}/semantic"),
    ("POST", "/documents/{doc_id}/embedding"),
    ("POST", "/documents/{doc_id}/graph_load"),
}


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


def _calls(dependant: Dependant) -> Iterator[Callable[..., Any]]:
    for d in dependant.dependencies:
        if d.call is not None:
            yield d.call
        yield from _calls(d)


def test_only_the_five_public_routes_skip_the_access_token_gate(app_env: None) -> None:
    from fdi.main import app

    gated: set[tuple[str, str]] = set()
    public: set[tuple[str, str]] = set()
    for ctx in iter_route_contexts(app.routes):
        dependant = getattr(ctx, "dependant", None)
        if dependant is None:  # docs, openapi.json: not API routes
            continue
        keys = {(m, str(ctx.path)) for m in ctx.methods or ()} - {("HEAD", str(ctx.path))}
        if require_access_token in set(_calls(dependant)):
            gated |= keys
        else:
            public |= keys
    assert len(gated) > 100  # guards against a vacuous walk
    assert public == PUBLIC


def test_only_an_admin_starts_a_step_by_its_name(app_env: None) -> None:
    from fdi.main import app

    for_admins = {
        (method, str(ctx.path)) for ctx in iter_route_contexts(app.routes)
        if (dependant := getattr(ctx, "dependant", None)) is not None
        and require_admin in set(_calls(dependant)) for method in ctx.methods or ()}
    assert for_admins >= STARTS_A_STEP
