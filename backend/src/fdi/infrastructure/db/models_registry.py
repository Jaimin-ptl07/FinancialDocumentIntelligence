"""Imports every module that defines ORM classes, so `Base.metadata` holds every table.

Alembic's `env.py`, the API app and the worker app import this module; the metadata
freeze test reads `Base` through it. Each module's `models` is added here when the
module moves in.
"""

import fdi.modules.agents.models  # noqa: F401
import fdi.modules.audit.models  # noqa: F401
import fdi.modules.companies.models  # noqa: F401
import fdi.modules.documents.models  # noqa: F401
import fdi.modules.evaluation.models  # noqa: F401
import fdi.modules.extraction.models  # noqa: F401
import fdi.modules.facts.models  # noqa: F401
import fdi.modules.identity.models  # noqa: F401
import fdi.modules.jobs.models  # noqa: F401
import fdi.modules.llmops.models  # noqa: F401
import fdi.modules.research.models  # noqa: F401
import fdi.modules.retrieval.models  # noqa: F401
import fdi.modules.usage.models  # noqa: F401
from fdi.infrastructure.db.base import Base

__all__ = ["Base"]
