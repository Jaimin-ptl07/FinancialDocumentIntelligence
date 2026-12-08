"""audit: the append-only Audit log (UX7, #88, ADR-0018).

The public API of this module: what other modules use, and nothing more. Never ORM
models, never routers (the composition root imports `router` directly). Event vocabulary
(ActorKind, AuditPath, clip, ...) lives in `fdi.modules.audit.domain`.
"""

from fdi.modules.audit.dependencies import audited
from fdi.modules.audit.repositories.events import record_audit
from fdi.modules.audit.repositories.log import (
    company_of_read,
    company_of_report,
    fiscal_year_of_report,
    schema_name,
)

__all__ = [
    "audited",
    "company_of_read",
    "company_of_report",
    "fiscal_year_of_report",
    "record_audit",
    "schema_name",
]
