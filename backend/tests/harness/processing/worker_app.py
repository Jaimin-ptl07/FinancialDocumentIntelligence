"""The worker's Celery app for the harness: `celery -A tests.harness.processing.worker_app`.

The product's own app and tasks, with two clients replaced: the embedding model
and the vector store (`stand_ins`). Everything else, the Azure clients included,
is the product's, so what a scenario measures is the real pipeline.
"""

import os

from fdi.infrastructure.embeddings.bge import BgeEmbeddingClient
from fdi.modules.retrieval.infrastructure.milvus import MilvusVectorStore
from fdi.workers.app import app
from tests.harness.processing.stand_ins import HashEmbedder, HttpVectorStore

# Not an FDI_ name: Settings refuses those it does not know.
VECTORS_URL_VARIABLE = "HARNESS_VECTORS_URL"
_VECTORS_URL = os.environ[VECTORS_URL_VARIABLE]

BgeEmbeddingClient.from_settings = staticmethod(  # type: ignore[method-assign,assignment]
    lambda settings: HashEmbedder(settings.embed_model))
MilvusVectorStore.from_settings = staticmethod(  # type: ignore[method-assign,assignment]
    lambda settings: HttpVectorStore(_VECTORS_URL))

__all__ = ["app"]
