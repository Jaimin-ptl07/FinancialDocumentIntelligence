"""Importing this package registers companies' stages (the issuer stage, and
filing the Report under its Company) into
`fdi.modules.documents.pipeline.registry.REGISTRY`.

The process-wide collector, `fdi.workers.composition`, imports it."""

from fdi.modules.companies.stages import (
    company_link as company_link,  # noqa: F401 - import for its registration side effect
)
from fdi.modules.companies.stages import (
    issuer as issuer,  # noqa: F401 - import for its registration side effect
)
