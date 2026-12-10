"""FastAPI application factory (`uvicorn fdi.main:app`).

`create_app` builds the app: monitoring, error handlers, middleware and the
route table (`fdi.api.router`). Its lifespan -- the API process's composition
root, which builds the engine and clients -- is `fdi.lifespan`.
"""

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pydantic import ValidationError
from sentry_sdk.integrations.fastapi import FastApiIntegration
from sentry_sdk.integrations.starlette import StarletteIntegration

import fdi.infrastructure.db.models_registry  # noqa: F401  -- every ORM class on Base.metadata
from fdi.api.errors import install_error_handlers
from fdi.api.middleware import CorrelationIdMiddleware
from fdi.api.router import include_routers
from fdi.core.config import get_settings
from fdi.lifespan import lifespan
from fdi.modules.jobs import EXPOSED_HEADERS
from fdi.observability.sentry import init_sentry
from fdi.observability.tracing import instrument_fastapi, setup_process_tracing

# The historical hardcoded value, now the FALLBACK rather than the policy: the
# Next.js dev server (SP-1/SP-18), which fetches this API cross-origin. Without
# CORS the browser lets the request go out but forbids the JS from READING the
# response -- even a simple GET -- so the UI's job view never populates and
# SP-1 done-criterion 6 silently fails, while curl/httpx (which enforce no
# origin policy) pass. That gap is exactly why the e2e httpx test cannot catch
# this and a real browser must.
_DEFAULT_CORS_ORIGINS = ["http://localhost:3000"]


def _cors_origins() -> list[str]:
    """`FDI_CORS_ORIGINS`, or the dev default when Settings cannot be built.

    The guard is structural, not defensive padding. `app = create_app()` at
    the bottom of this module means create_app runs at IMPORT time -- during
    pytest COLLECTION, where tests/conftest.py::_isolate_fdi_env has
    deliberately cleared every FDI_ variable so a developer's stray FDI_FOO=1
    cannot fail unrelated tests. An unguarded get_settings() here would raise
    `6 validation errors for Settings` and take the whole suite down with it.

    Narrow on purpose: ValidationError is the ONE failure an unconfigured
    environment produces (the required-field errors, and the unknown-FDI_-var
    ValueError that the model_validator raises and pydantic wraps). Anything
    else is a real bug and must still propagate.
    """
    try:
        return list(get_settings().cors_origins)
    except ValidationError:
        return list(_DEFAULT_CORS_ORIGINS)


def _sentry_dsn() -> str | None:
    """`FDI_SENTRY_DSN`, or None when Settings cannot be built.

    Same narrow guard as `_cors_origins`, same reason: create_app runs at
    import time under pytest collection with every FDI_ variable cleared, and
    monitoring must fall back to "off", never take collection down.
    """
    try:
        return get_settings().sentry_dsn
    except ValidationError:
        return None


def create_app() -> FastAPI:
    # Before the app is built: the Starlette integration instruments
    # Starlette.__call__, and a DSN-less deployment must initialise nothing at
    # all (obs/sentry.py's no-op contract).
    sentry_on = init_sentry(_sentry_dsn(), FastApiIntegration(), StarletteIntegration(),
                            tracing=True)
    # S10 (ADR-0015): OpenTelemetry spans, exported by Sentry when it is on.
    tracing_on = setup_process_tracing("fdi-api", sentry_active=sentry_on)
    # docs_url/redoc_url/openapi_url None: FastAPI mounts these on the APP,
    # not either router, so the auth gate below never covers them -- and an
    # anonymous /openapi.json is a complete inventory of every protected
    # route with request schemas, i.e. exactly the reconnaissance the gate
    # exists to prevent. Disabled outright rather than moved behind the gate:
    # the one thing nobody needs Swagger UI to read is the route table. The
    # HTTP suite is this API's contract; there is no Swagger to lose.
    app = FastAPI(
        title="Financial Document Intelligence",
        version="0.1.0",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    install_error_handlers(app)
    if tracing_on:
        instrument_fastapi(app)
    # Must sit INSIDE ServerErrorMiddleware (which is always outermost) so that
    # the id is still bound when `errors._unhandled` renders a 500 and reaches
    # for `instance`. add_middleware() prepends, so this is exactly where a
    # user middleware goes; there is no arrangement that puts it outside.
    app.add_middleware(CorrelationIdMiddleware)
    # Added last, so it is the OUTERMOST user middleware: a preflight OPTIONS is
    # answered here and short-circuits before it can reach correlation binding or
    # routing, and the ACAO header is attached to every response on the way out,
    # including the ones the correlation middleware wrapped.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_cors_origins(),
        # The dev UI calls /auth/* cross-origin with credentials so the
        # httpOnly refresh cookie can be set and sent (T4). Safe only because
        # the origins are an explicit allowlist -- never "*".
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        # Without this a cross-origin script cannot read quota headers (T7).
        expose_headers=EXPOSED_HEADERS,
    )
    # Every router, in registration order, each protected one behind the
    # access-token gate (see `fdi.api.router.include_routers`).
    include_routers(app)
    return app


app = create_app()
