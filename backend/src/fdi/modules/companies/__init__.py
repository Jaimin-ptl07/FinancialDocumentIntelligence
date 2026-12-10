"""companies: the Company registry (ADR-0003) -- identifying a Report's issuer (the
issuer stage), filing Reports under Companies, an Invitee's curation and
confirmations, uploading into and erasing from a Company (with the Report-erase
hooks other modules register), Workspaces, and corpus-level cross-document
entity resolution. Its pure domain (issuer, company names, cross-document
clustering) is in `domain/`.

The public API of this module: what other modules use, and nothing more. Never ORM
models, never routers (the composition root imports `routers.*` directly). The
pure domain types are public through `fdi.modules.companies.domain`.

The names load on first use (PEP 562), not when the package is imported. A lower
module's repository reads `fdi.modules.companies.models` for an Option-1 join
(audit's `repositories.log` names a Company, a Workspace or a Report link change
in its event summaries). Importing that file runs this `__init__` first. If
`__init__` loaded the registry, the routers' views and the erase services eagerly,
they would import audit (and documents, jobs, usage) while audit is still
half-initialised: an import cycle. Loading lazily keeps `import
fdi.modules.companies.models` light -- and a module that only registers a
Report-erase hook loads just the leaf `erase` module.
"""

from importlib import import_module
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    # HTTP glue research's /api/v1/reports shares (R11.3): a refused change as an
    # HTTP error, and the registry's values mapped to the response bodies.
    from fdi.modules.companies.dependencies import change_out, refused, report_out

    # Report-erase hooks (R3.4): the types another module registers with.
    from fdi.modules.companies.erase import EraseContext, ReportEraseHook, ReportEraseHooks

    # Repositories: Company registry persistence.
    from fdi.modules.companies.repositories.companies import CompanyRepository

    # Views research's /api/v1/reports serves (R11.3).
    from fdi.modules.companies.schemas import ChangeListOut, ReportListOut, ReportOut

    # Services: corpus-level entity resolution, the process's erase-hook registry
    # (filled by the composition root), the company registry, and resolving
    # Reports in their own transactions (the worker after the issuer stage; the
    # backfill CLI).
    from fdi.modules.companies.services.crossdoc import resolve_entities
    from fdi.modules.companies.services.filings import ERASE_HOOKS
    from fdi.modules.companies.services.registry import CompanyCurationError, CompanyRegistry
    from fdi.modules.companies.services.resolution import backfill_companies, resolve_and_commit

    # Stages: the issuer stage's name (the worker resolves a Report once it completes).
    from fdi.modules.companies.stages.issuer import ISSUER_STAGE

_EXPORTS: dict[str, str] = {
    "change_out": "fdi.modules.companies.dependencies",
    "refused": "fdi.modules.companies.dependencies",
    "report_out": "fdi.modules.companies.dependencies",
    "EraseContext": "fdi.modules.companies.erase",
    "ReportEraseHook": "fdi.modules.companies.erase",
    "ReportEraseHooks": "fdi.modules.companies.erase",
    "CompanyRepository": "fdi.modules.companies.repositories.companies",
    "ChangeListOut": "fdi.modules.companies.schemas",
    "ReportListOut": "fdi.modules.companies.schemas",
    "ReportOut": "fdi.modules.companies.schemas",
    "resolve_entities": "fdi.modules.companies.services.crossdoc",
    "ERASE_HOOKS": "fdi.modules.companies.services.filings",
    "CompanyCurationError": "fdi.modules.companies.services.registry",
    "CompanyRegistry": "fdi.modules.companies.services.registry",
    "backfill_companies": "fdi.modules.companies.services.resolution",
    "resolve_and_commit": "fdi.modules.companies.services.resolution",
    "ISSUER_STAGE": "fdi.modules.companies.stages.issuer",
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
    # dependencies (HTTP glue)
    "change_out",
    "refused",
    "report_out",
    # erase hooks
    "EraseContext",
    "ReportEraseHook",
    "ReportEraseHooks",
    # repositories
    "CompanyRepository",
    # schemas
    "ChangeListOut",
    "ReportListOut",
    "ReportOut",
    # services
    "ERASE_HOOKS",
    "CompanyCurationError",
    "CompanyRegistry",
    "backfill_companies",
    "resolve_and_commit",
    "resolve_entities",
    # stages
    "ISSUER_STAGE",
]
