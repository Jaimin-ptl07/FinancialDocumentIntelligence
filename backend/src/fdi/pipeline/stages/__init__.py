"""Importing this package registers every built-in stage.

Documents', companies' and facts' stages register from their own packages
(`fdi.modules.documents.stages`, `fdi.modules.companies.stages`,
`fdi.modules.facts.stages`, imported first below); the rest still live here
until their module tasks move them (Tasks 13-14). Task 19 hands the
collecting to `fdi.workers.composition`.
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
from fdi.modules.retrieval.stages import chunks as chunks
from fdi.modules.retrieval.stages import embedding as embedding
from fdi.modules.retrieval.stages import graphload as graphload
from fdi.modules.retrieval.stages import index as index
