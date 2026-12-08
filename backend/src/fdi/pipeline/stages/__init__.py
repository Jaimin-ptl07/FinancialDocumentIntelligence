"""Importing this package registers every built-in stage.

Documents' stages register from their own package (`fdi.modules.documents.stages`,
imported first below); the rest still live here until their module tasks move
them (Tasks 11-14). Task 19 hands the collecting to `fdi.workers.composition`.
Registration order does not reach behaviour: `DagResolver` orders stages by
(depth, name), never by registration.
"""

from fdi.modules.documents import (
    stages as documents_stages,  # noqa: F401 - import for its registration side effect
)
from fdi.pipeline.stages import (
    chunks as chunks,  # noqa: F401 - import for its registration side effect
)
from fdi.pipeline.stages import (
    embedding as embedding,  # noqa: F401 - import for its registration side effect
)
from fdi.pipeline.stages import (
    fog_mapping as fog_mapping,  # noqa: F401 - import for its registration side effect
)
from fdi.pipeline.stages import (
    fog_objects as fog_objects,  # noqa: F401 - import for its registration side effect
)
from fdi.pipeline.stages import (
    fog_reason as fog_reason,  # noqa: F401 - import for its registration side effect
)
from fdi.pipeline.stages import (
    graphload as graphload,  # noqa: F401 - import for its registration side effect
)
from fdi.pipeline.stages import (
    index as index,  # noqa: F401 - import for its registration side effect
)
from fdi.pipeline.stages import (
    issuer as issuer,  # noqa: F401 - import for its registration side effect
)
from fdi.pipeline.stages import (
    note_index as note_index,  # noqa: F401 - import for its registration side effect
)
from fdi.pipeline.stages import (
    statement_index as statement_index,  # noqa: F401 - import for its registration side effect
)
