"""identity: Invitee accounts, the JWT session routes and the auth gate (ADR-0002).

The public API of this module: what other modules use, and nothing more. Never ORM
models, never routers (the composition root imports `routers.auth` directly).
"""

from fdi.modules.identity.dependencies import (
    AdminUserDep,
    CurrentUserDep,
    require_access_token,
)
from fdi.modules.identity.repository import is_admin

__all__ = ["AdminUserDep", "CurrentUserDep", "is_admin", "require_access_token"]
