"""Importing this package registers facts' stages (the FOG stages -- objects,
mapping, reasoning -- and the statement and note indexes, R3.9) into
`fdi.modules.documents.pipeline.registry.REGISTRY`.

The process-wide collector imports it (today `fdi.pipeline.stages`, which also
registers the stages not yet moved into their modules; Task 19 hands the
collecting to `fdi.workers.composition`)."""

from fdi.modules.facts.stages import (
    fog_mapping as fog_mapping,  # noqa: F401 - import for its registration side effect
)
from fdi.modules.facts.stages import (
    fog_objects as fog_objects,  # noqa: F401 - import for its registration side effect
)
from fdi.modules.facts.stages import (
    fog_reason as fog_reason,  # noqa: F401 - import for its registration side effect
)
from fdi.modules.facts.stages import (
    note_index as note_index,  # noqa: F401 - import for its registration side effect
)
from fdi.modules.facts.stages import (
    statement_index as statement_index,  # noqa: F401 - import for its registration side effect
)
