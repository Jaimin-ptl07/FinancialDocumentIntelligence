"""Which routes write an Audit event (UX7, #88, ADR-0018).

A mutating route declares the action(s) it records with `@audited(...)`:

    @router.post("")
    @audited("company.created")
    async def create_company(...): ...
        record_audit(session, action="company.created", ...)

The declaration is what `tests/unit/test_audit_coverage.py` checks every
POST/PUT/PATCH/DELETE route of `/api/v1` against: each one is either
`@audited` or on that test's allowlist with a reason. The integration tests
then check a declared route really writes exactly one row with one of its
declared actions.

The row itself is written by `fdi.modules.audit.repositories.events.record_audit`
in the route's own transaction -- never here, never after the commit.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypeVar

from fdi.modules.audit.domain.events import validate_action

F = TypeVar("F", bound=Callable[..., Any])

# endpoint function -> the actions it may record (exactly one per call).
AUDITED: dict[Callable[..., Any], frozenset[str]] = {}


def audited(*actions: str) -> Callable[[F], F]:
    """Declare the Audit event action(s) a route records; returns the
    function unchanged, so it composes with FastAPI's decorators in either
    order."""
    if not actions:
        raise ValueError("audited() needs at least one action")
    declared = frozenset(validate_action(a) for a in actions)

    def mark(fn: F) -> F:
        AUDITED[fn] = AUDITED.get(fn, frozenset()) | declared
        return fn

    return mark
