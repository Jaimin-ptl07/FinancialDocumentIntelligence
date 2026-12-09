"""The public probes: `/health` (liveness) and `/ready` (readiness).

Every protected route lives in a module (or an app-level router beside this one);
`fdi.api.router.include_routers` includes each with the access-token dependency, so
"every route except /health, /ready and /auth/* needs a token" (ADR-0002) is enforced
at the include site, not by each route remembering. /health and /ready live on
`public_router` because infrastructure probes must never depend on credentials -- an
unauthenticated kubelet restarting the API is worse than any hole the probe could
leak. Was `fdi.api.routes` (with `ReadyView` from `fdi.api.schemas`), Task 19.
"""

import contextlib
from collections.abc import Awaitable, Callable

import sqlalchemy
import structlog
from fastapi import APIRouter, Response, status
from pydantic import BaseModel

from fdi.core.config import get_settings
from fdi.infrastructure.broker.health import check_broker
from fdi.infrastructure.db.engine import SessionDep
from fdi.modules.documents import StoreDep

log = structlog.get_logger(__name__)

public_router = APIRouter()


class ReadyView(BaseModel):
    postgres: bool
    s3: bool
    broker: bool


@public_router.get("/health")
async def health() -> dict[str, str]:
    """Liveness only. Must never touch a backend, or a DB blip restarts the API.

    Takes no `SessionDep`/`StoreDep` *by construction*, which is the only thing
    that actually enforces this -- a dependency here would open a connection
    before the body ran, and the body would still look backend-free.
    """
    return {"status": "ok"}


async def _probe(name: str, check: Callable[[], Awaitable[object]]) -> bool:
    """Run one readiness check. Never raises; a probe that can raise cannot report.

    The `log` call is suppressed for the same reason `api.errors._unhandled`
    suppresses its own: an unconfigured structlog renders through rich, which is
    unencodable on cp1252 stdout, and the UnicodeEncodeError would escape this
    `except` and turn a clean 503 into a bodyless 500 -- i.e. the endpoint whose
    entire job is to report the outage becomes a second outage. This is the only
    class of place that earns the suppression: `/ready` and the 500 handler are
    the two responses that ARE the diagnostic. `pipeline.queued` below is
    deliberately NOT suppressed -- a broken logger on the normal path should be
    loud.

    `warning` + `repr`, not `exception`: an orchestrator polls /ready every few
    seconds, so a full traceback per poll against a down backend is a log flood
    that buries the first one -- which is the only one that says when it started.
    """
    try:
        await check()
        return True
    except Exception as exc:
        with contextlib.suppress(Exception):
            log.warning(f"ready.{name}_failed", error=repr(exc))
        return False


@public_router.get("/ready", response_model=ReadyView)
async def ready(session: SessionDep, store: StoreDep, response: Response) -> ReadyView:
    """Readiness: can this instance actually serve traffic?

    All three backends are probed because /ping-job needs all three: it writes a
    row, the worker reads the bucket, and the publish goes to the broker. A
    `broker=True` literal -- which is what this endpoint shipped as -- is not a
    cheap approximation of that, it is a field that reports success without
    looking, on the one endpoint whose only product is the looking.
    """
    postgres_ok = await _probe(
        "postgres", lambda: session.execute(sqlalchemy.text("SELECT 1"))
    )
    s3_ok = await _probe("s3", store.ensure_bucket)
    broker_ok = await _probe("broker", lambda: check_broker(get_settings().broker_url))

    view = ReadyView(postgres=postgres_ok, s3=s3_ok, broker=broker_ok)
    if not (postgres_ok and s3_ok and broker_ok):
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return view
