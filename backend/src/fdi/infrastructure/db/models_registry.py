"""Imports every module that defines ORM classes, so `Base.metadata` holds every table.

Alembic's `env.py` and the app and worker boot import this module; the metadata freeze
test runs against it. Each module's `models` is added here when the module moves in.
"""

import fdi.platform.db.models  # noqa: F401
