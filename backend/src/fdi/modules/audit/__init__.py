"""audit: the append-only Audit log (UX7, #88, ADR-0018).

The public API of this module: what other modules use, and nothing more. Never ORM
models, never routers (the composition root imports `router` directly). Event vocabulary
(ActorKind, AuditPath, clip, ...) lives in `fdi.modules.audit.domain`.

The names load on first use (PEP 562, the default template since R12.1; retrofitted
in Task 19), not when the package is imported, so importing a submodule (its
`domain`, its `models`) never pulls in the whole module.
"""

from importlib import import_module
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fdi.modules.audit.dependencies import audited
    from fdi.modules.audit.repositories.events import record_audit
    from fdi.modules.audit.repositories.log import (
        company_of_read,
        company_of_report,
        fiscal_year_of_report,
        schema_name,
    )

_EXPORTS: dict[str, str] = {
    "audited": "fdi.modules.audit.dependencies",
    "record_audit": "fdi.modules.audit.repositories.events",
    "company_of_read": "fdi.modules.audit.repositories.log",
    "company_of_report": "fdi.modules.audit.repositories.log",
    "fiscal_year_of_report": "fdi.modules.audit.repositories.log",
    "schema_name": "fdi.modules.audit.repositories.log",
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
    "audited",
    "company_of_read",
    "company_of_report",
    "fiscal_year_of_report",
    "record_audit",
    "schema_name",
]
