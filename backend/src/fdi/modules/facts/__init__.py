"""facts: Financial facts (S5, ADR-0006) -- the FOG stages that read a Report's
statements and notes (objects, mapping, reasoning; the statement and note
indexes), the projection of a Report into Observations and validation results,
the Financial facts re-derived from them per Company, and the Calculation
engine over them. Its pure domain (the FOG, fact selection, projection,
validation, confidence, coverage, the taxonomy, the Calculation engine and
Evidence ids) is in `domain/`.

The public API of this module: what other modules use, and nothing more. Never ORM
models, never routers (the composition root imports `router` directly). The pure
domain types are public through `fdi.modules.facts.domain`.

The names load on first use (PEP 562, the default template since R12.1), not when
the package is imported. Importing any `fdi.modules.facts.domain` module runs this
`__init__` first; loading the service and the stages eagerly would make every pure
domain import (agents' `core.claims` reads `domain.financial_facts`) pull in
sqlalchemy, the companies and documents repositories and the model clients -- and
would register facts' stages as an import side effect. Stages register only
when the collector imports `fdi.modules.facts.stages` (or a stage is named).
"""

from importlib import import_module
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    # Asking for a Report's facts to be stored again, with the correction that needs it.
    from fdi.modules.facts.requests import request_facts

    # Service: the Financial fact service, its refusal, projecting one Report in its
    # own session (the worker, the API and `fdi-facts`), reading the standard schema
    # document, and the Report-erase hook the composition root registers (R3.4).
    from fdi.modules.facts.service import (
        ArtifactUnreadable,
        FinancialFactsError,
        FinancialFactService,
        project_document,
        read_json_document,
        register_erase_hooks,
    )

    # Stages: the mapping stage the registry eval runs off-DAG, and the reasoning stage.
    from fdi.modules.facts.stages.fog_mapping import FogMappingStage
    from fdi.modules.facts.stages.fog_reason import FogReasonStage

_EXPORTS: dict[str, str] = {
    "request_facts": "fdi.modules.facts.requests",
    "ArtifactUnreadable": "fdi.modules.facts.service",
    "FinancialFactsError": "fdi.modules.facts.service",
    "FinancialFactService": "fdi.modules.facts.service",
    "project_document": "fdi.modules.facts.service",
    "read_json_document": "fdi.modules.facts.service",
    "register_erase_hooks": "fdi.modules.facts.service",
    "FogMappingStage": "fdi.modules.facts.stages.fog_mapping",
    "FogReasonStage": "fdi.modules.facts.stages.fog_reason",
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
    # service
    "ArtifactUnreadable",
    "FinancialFactService",
    "FinancialFactsError",
    "project_document",
    "read_json_document",
    "register_erase_hooks",
    "request_facts",
    # stages
    "FogMappingStage",
    "FogReasonStage",
]
