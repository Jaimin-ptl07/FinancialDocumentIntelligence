"""The request's correlation id as a FastAPI dependency (ruling R23.1). Moved out of
`fdi.modules.jobs.dependencies`; it only reads the id `CorrelationIdMiddleware` bound."""

from typing import Annotated

from fastapi import Depends

from fdi.platform.obs.logging import get_correlation_id as _get_bound_correlation_id


def get_correlation_id() -> str:
    """The id `CorrelationIdMiddleware` bound for this request.

    Raises rather than returning `""`. `get_correlation_id()` returns the empty
    string when unbound, never None -- so the obvious call site writes a `str`
    that satisfies the repository's signature, satisfies mypy, and means nothing,
    and `ix_jobs_correlation_id` collects one entry shared by every context-less
    job. There are three ways to spell "absent" (NULL, "", a real id) and only
    one of them any type checker objects to.

    An empty id here is a wiring bug -- the middleware is missing -- so it fails
    loudly as a 500 with a traceback naming this function, instead of quietly
    poisoning a column that a later index scan will have to be trusted.
    """
    correlation_id = _get_bound_correlation_id()
    if not correlation_id:
        raise RuntimeError(
            "No correlation id bound for this request. CorrelationIdMiddleware "
            "must be installed on the app -- see fdi.api.app.create_app."
        )
    return correlation_id


CorrelationIdDep = Annotated[str, Depends(get_correlation_id)]
