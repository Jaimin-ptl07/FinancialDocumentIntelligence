"""Importing this package registers every built-in stage."""

from fdi.modules.documents.stages import ast as ast
from fdi.modules.documents.stages import basis as basis
from fdi.modules.documents.stages import graph as graph
from fdi.modules.documents.stages import knowledge as knowledge
from fdi.modules.documents.stages import linking as linking
from fdi.modules.documents.stages import normalize as normalize
from fdi.modules.documents.stages import (
    ocr as ocr,  # noqa: F401 - import for its registration side effect
)
from fdi.modules.documents.stages import ontology as ontology
from fdi.modules.documents.stages import (
    ping as ping,  # noqa: F401 - import for its registration side effect
)
from fdi.modules.documents.stages import provenance as provenance
from fdi.modules.documents.stages import quality as quality
from fdi.modules.documents.stages import semantic as semantic
from fdi.modules.documents.stages import structure as structure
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
