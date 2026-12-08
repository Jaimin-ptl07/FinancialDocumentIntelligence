"""identity: Invitee accounts, the JWT session routes and the auth gate (ADR-0002).

The public API of this module. Other modules import these names from
`fdi.modules.identity`, never its submodules.
"""

from fdi.modules.identity.dependencies import (
    AdminUserDep,
    CurrentUserDep,
    require_access_token,
    require_admin,
)
from fdi.modules.identity.models import AppUser
from fdi.modules.identity.routers.auth import auth_router

__all__ = [
    "AdminUserDep",
    "AppUser",
    "CurrentUserDep",
    "auth_router",
    "require_access_token",
    "require_admin",
]
