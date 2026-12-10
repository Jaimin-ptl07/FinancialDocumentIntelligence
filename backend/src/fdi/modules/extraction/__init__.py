"""extraction: Extraction schemas (S3, ADR-0004) -- the standard schema and each
Invitee's own, their drafts and published versions -- the extraction engine that
reads a schema's Fields from a Report (plan, reuse fresh reads, one retrieval and one
model call per Retrieval Unit, immutable `field_read` rows), Extraction runs and the
review of Extracted values, the configured schema DOCUMENT behind
`POST /extract/document` and the factsheet, and the `extract` / `factsheet` /
`extraction` API jobs. Its pure domain (the schema model and validation, Field
specs and prompts, the extraction plan, value judging, run comparison, the schema
builder) is in `domain/`.

The public API of this module: what other modules use, and nothing more. Never ORM
models, never routers (the composition root imports the routers directly), never the
Azure client adapter (`infrastructure/`: the composition roots build it). The pure
domain is public through `fdi.modules.extraction.domain`.

The names load on first use (PEP 562, the default template since R12.1), not when
the package is imported. Importing any `fdi.modules.extraction.domain` module runs
this `__init__` first; loading the services eagerly would make every pure domain
import pull in sqlalchemy and the documents, retrieval and facts services. Two lower
modules read extraction's models (Option 1): facts' repository (the reviewed
Extracted values, filtered on `authoritative_read`, R3.5) and audit's repositories
(the audit backfill); loading this package eagerly from there would cycle.
"""

from importlib import import_module
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    # The model-call seam the agent runtime and its tools are typed with
    # (`ExtractorClient`), and the services: Extraction runs (and the worker's
    # `execute_run`), their views, the schema service, and the configured schema
    # document's store.
    from fdi.modules.extraction.services.execution import execute_run
    from fdi.modules.extraction.services.extractor.prompting import ExtractorClient
    from fdi.modules.extraction.services.runs import ExtractionService
    from fdi.modules.extraction.services.schema_store import load_schema
    from fdi.modules.extraction.services.schema_values import VersionView
    from fdi.modules.extraction.services.schemas import SchemaService
    from fdi.modules.extraction.services.values import EngineDeps, PlanView, ResultTable

_EXPORTS: dict[str, str] = {
    "ExtractorClient": "fdi.modules.extraction.services.extractor.prompting",
    "execute_run": "fdi.modules.extraction.services.execution",
    "ExtractionService": "fdi.modules.extraction.services.runs",
    "load_schema": "fdi.modules.extraction.services.schema_store",
    "SchemaService": "fdi.modules.extraction.services.schemas",
    "VersionView": "fdi.modules.extraction.services.schema_values",
    "EngineDeps": "fdi.modules.extraction.services.values",
    "PlanView": "fdi.modules.extraction.services.values",
    "ResultTable": "fdi.modules.extraction.services.values",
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
    # the model-call seam
    "ExtractorClient",
    # services
    "EngineDeps",
    "ExtractionService",
    "PlanView",
    "ResultTable",
    "SchemaService",
    "VersionView",
    "execute_run",
    "load_schema",
]
