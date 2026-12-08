"""identity: Invitee accounts, the JWT session routes and the auth gate (ADR-0002).

The public API of this module: what other modules use, and nothing more. Never ORM
models, never routers (the composition root imports `routers.auth` directly).
"""

from fdi.modules.identity.dependencies import (
    AdminUserDep,
    CurrentUserDep,
    require_access_token,
)

__all__ = ["AdminUserDep", "CurrentUserDep", "require_access_token"]
