"""Importing this package registers companies' stage (the issuer stage) into
`fdi.modules.documents.pipeline.registry.REGISTRY`.

The process-wide collector imports it (today `fdi.pipeline.stages`, which also
registers the stages not yet moved into their modules; Task 19 hands the
collecting to `fdi.workers.composition`)."""

from fdi.modules.companies.stages import (
    issuer as issuer,  # noqa: F401 - import for its registration side effect
)
