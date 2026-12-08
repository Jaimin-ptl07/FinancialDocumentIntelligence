"""The auth gate (ADR-0002): the access-token check every protected route
sits behind, the caller's id it yields, and the admin check.

Cut out of `fdi.modules.identity.routers.auth` (whose /auth/* session routes stay there) and
`fdi.api.deps` (ruling R3.7/R3.11): every router needs `CurrentUserDep`, so
it belongs to identity's public API, below every other module.
"""

from typing import Annotated

from fastapi import Depends, HTTPException, Request, status

from fdi.infrastructure.db.engine import SessionDep
from fdi.modules.identity.models import AppUser
from fdi.platform.config import get_settings
from fdi.platform.security import BEARER_SCHEME, InvalidTokenError, verify_access_token


def require_access_token(request: Request) -> str:
    """The gate dependency: the authenticated user id, or a 401.

    Returns the id so routes that need identity (job ownership, per-user
    quotas) can take `Annotated[str, Depends(require_access_token)]` and be
    served by the same decode -- one token, one verification, no second
    parse. WWW-Authenticate rides the 401 per RFC 9110 s11.6.1; the problem
    renderer preserves exception headers, so it survives to the wire.
    """
    header = request.headers.get("Authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != BEARER_SCHEME.lower() or not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="An access token is required.",
            headers={"WWW-Authenticate": BEARER_SCHEME},
        )
    try:
        return verify_access_token(token, secret=get_settings().auth_secret)
    except InvalidTokenError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="The access token is invalid or has expired.",
            headers={"WWW-Authenticate": BEARER_SCHEME},
        ) from None


# The caller's (Invitee's) id, for routes that need identity: job ownership,
# the Company change log, Workspace ownership. FastAPI caches a dependency
# per request, so this is the same decode the include-level gate already
# did -- not a second verification.
CurrentUserDep = Annotated[str, Depends(require_access_token)]


def _access_token_user(request: Request) -> str:
    """`require_access_token`, as the admin check's own dependency. It was a
    separate callable while the gate and the admin check lived in two
    modules that imported each other; it stays one, so the admin routes'
    dependency graph is unchanged."""
    return require_access_token(request)


async def require_admin(
    session: SessionDep, user_id: Annotated[str, Depends(_access_token_user)]
) -> str:
    """The caller's id when they are an admin (`app_user.is_admin`), else a
    403. Read from the database on every request, not from the token: an
    admin flag revoked, or the account deactivated, takes effect at once."""
    user = await session.get(AppUser, user_id)
    if user is None or not user.is_admin or not user.active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                            detail="This is for admins only.")
    return user_id


# The caller's id, for admin-only routes (the prompt and model registry).
AdminUserDep = Annotated[str, Depends(require_admin)]
