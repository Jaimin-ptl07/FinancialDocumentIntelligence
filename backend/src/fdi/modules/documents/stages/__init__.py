"""Importing this package registers every documents stage (OCR through the
structure graph) into `fdi.modules.documents.pipeline.registry.REGISTRY`.

The process-wide collector imports it (today `fdi.pipeline.stages`, which also
registers the stages not yet moved into their modules; Task 19 hands the
collecting to `fdi.workers.composition`)."""

from fdi.modules.documents.stages import (
    ast as ast,  # noqa: F401 - import for its registration side effect
)
from fdi.modules.documents.stages import (
    basis as basis,  # noqa: F401 - import for its registration side effect
)
from fdi.modules.documents.stages import (
    graph as graph,  # noqa: F401 - import for its registration side effect
)
from fdi.modules.documents.stages import (
    knowledge as knowledge,  # noqa: F401 - import for its registration side effect
)
from fdi.modules.documents.stages import (
    linking as linking,  # noqa: F401 - import for its registration side effect
)
from fdi.modules.documents.stages import (
    normalize as normalize,  # noqa: F401 - import for its registration side effect
)
from fdi.modules.documents.stages import (
    ocr as ocr,  # noqa: F401 - import for its registration side effect
)
from fdi.modules.documents.stages import (
    ontology as ontology,  # noqa: F401 - import for its registration side effect
)
from fdi.modules.documents.stages import (
    ping as ping,  # noqa: F401 - import for its registration side effect
)
from fdi.modules.documents.stages import (
    provenance as provenance,  # noqa: F401 - import for its registration side effect
)
from fdi.modules.documents.stages import (
    quality as quality,  # noqa: F401 - import for its registration side effect
)
from fdi.modules.documents.stages import (
    semantic as semantic,  # noqa: F401 - import for its registration side effect
)
from fdi.modules.documents.stages import (
    structure as structure,  # noqa: F401 - import for its registration side effect
)
