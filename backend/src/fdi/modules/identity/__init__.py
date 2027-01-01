"""identity: Invitee accounts, the JWT session routes and the auth gate (ADR-0002).

The public API of this module: what other modules use, and nothing more. Never ORM
models, never routers (the composition root imports `router` directly).

The names load on first use (PEP 562, the default template since R12.1), not when
the package is imported, so importing a submodule (its
`domain`, its `models`) never pulls in the whole module.
"""

from importlib import import_module
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fdi.modules.identity.dependencies import (
        AdminUserDep,
        CurrentUserDep,
        require_access_token,
        require_admin,
    )
    from fdi.modules.identity.repository import is_admin

_EXPORTS: dict[str, str] = {
    "AdminUserDep": "fdi.modules.identity.dependencies",
    "CurrentUserDep": "fdi.modules.identity.dependencies",
    "require_access_token": "fdi.modules.identity.dependencies",
    "require_admin": "fdi.modules.identity.dependencies",
    "is_admin": "fdi.modules.identity.repository",
}


def __getattr__(name: str) -> object:
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    """The public names even before first use (`dir()` would otherwise miss them)."""
    return sorted(set(globals()) | set(__all__))


__all__ = [
    "AdminUserDep",
    "CurrentUserDep",
    "is_admin",
    "require_access_token",
    "require_admin",
]
