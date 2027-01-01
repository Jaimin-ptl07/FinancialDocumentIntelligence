"""The worker's Celery app for the harness: `celery -A tests.harness.processing.worker_app`.

The product's own app and tasks with the clients `patches` replaces.
"""

from fdi.workers.app import app
from tests.harness.processing import patches  # noqa: F401  -- for its effect

__all__ = ["app"]
