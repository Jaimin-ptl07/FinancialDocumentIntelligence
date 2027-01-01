"""The API for the harness: `uvicorn tests.harness.processing.api_app:app`.

The product's own app with the clients `patches` replaces, so that deleting a
Report reaches the vector store its worker wrote to.
"""

from fdi.main import app
from tests.harness.processing import patches  # noqa: F401  -- for its effect

__all__ = ["app"]
