"""facts: Financial facts (S5, ADR-0006) -- the FOG stages that read a Report's
statements and notes (objects, mapping, reasoning; the statement and note
indexes), the projection of a Report into Observations and validation results,
the Financial facts re-derived from them per Company, and the Calculation
engine over them. Its pure domain (the FOG, fact selection, projection,
derivation, validation, confidence, coverage, the factsheet, XBRL, ratios, the
taxonomy, the Calculation engine and Evidence ids) is in `domain/`.

The public API of this module: what other modules use, and nothing more. Never ORM
models, never routers (the composition root imports `router` directly). The pure
domain types are public through `fdi.modules.facts.domain`.

Eager: no lower module reads `fdi.modules.facts.models` (R15.4).
"""

from fdi.modules.facts.service import (
    FinancialFactsError,
    FinancialFactService,
    project_document,
    read_json_document,
    register_erase_hooks,
)
from fdi.modules.facts.stages.fog_mapping import FogMappingStage
from fdi.modules.facts.stages.fog_reason import FogReasonStage

__all__ = [
    "FinancialFactService",
    "FinancialFactsError",
    "FogMappingStage",
    "FogReasonStage",
    "project_document",
    "read_json_document",
    "register_erase_hooks",
]
