"""Importing this package registers retrieval's stages (R3.9: the retrieval
chunks, their embeddings, the vector index and the structure-graph load) into
`fdi.modules.documents.pipeline.registry.REGISTRY`.

The process-wide collector imports it (today `fdi.pipeline.stages`; Task 19
hands the collecting to `fdi.workers.composition`)."""

from fdi.modules.retrieval.stages import (
    chunks as chunks,  # noqa: F401 - import for its registration side effect
)
from fdi.modules.retrieval.stages import (
    embedding as embedding,  # noqa: F401 - import for its registration side effect
)
from fdi.modules.retrieval.stages import (
    graphload as graphload,  # noqa: F401 - import for its registration side effect
)
from fdi.modules.retrieval.stages import (
    index as index,  # noqa: F401 - import for its registration side effect
)
