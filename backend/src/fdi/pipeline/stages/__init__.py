"""Importing this package registers every built-in stage.

Every module's stages register from their own packages
(`fdi.modules.documents.stages`, `fdi.modules.companies.stages`,
`fdi.modules.facts.stages`, `fdi.modules.retrieval.stages`), imported below.
Task 19 hands the collecting to `fdi.workers.composition`.
Registration order does not reach behaviour: `DagResolver` orders stages by
(depth, name), never by registration.
"""

from fdi.modules.companies import (
    stages as companies_stages,  # noqa: F401 - import for its registration side effect
)
from fdi.modules.documents import (
    stages as documents_stages,  # noqa: F401 - import for its registration side effect
)
from fdi.modules.facts import (
    stages as facts_stages,  # noqa: F401 - import for its registration side effect
)
from fdi.modules.retrieval import (
    stages as retrieval_stages,  # noqa: F401 - import for its registration side effect
)
