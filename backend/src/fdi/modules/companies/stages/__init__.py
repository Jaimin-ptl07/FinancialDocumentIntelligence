"""Importing this package registers companies' stage (the issuer stage) into
`fdi.modules.documents.pipeline.registry.REGISTRY`.

The process-wide collector, `fdi.workers.composition`, imports it."""

from fdi.modules.companies.stages import (
    issuer as issuer,  # noqa: F401 - import for its registration side effect
)
