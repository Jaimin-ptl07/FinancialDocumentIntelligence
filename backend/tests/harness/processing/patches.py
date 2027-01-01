"""Replaces two clients of the product when imported: the embedding model and the
vector store (`stand_ins`). Everything else, the Azure clients included, is the
product's, so what a scenario measures is the real pipeline."""

import os

from fdi.infrastructure.embeddings.bge import BgeEmbeddingClient
from fdi.modules.retrieval.infrastructure.milvus import MilvusVectorStore
from tests.harness.processing.stand_ins import HashEmbedder, HttpVectorStore

# Not an FDI_ name: Settings refuses those it does not know.
_VECTORS_URL = os.environ["HARNESS_VECTORS_URL"]

BgeEmbeddingClient.from_settings = staticmethod(  # type: ignore[method-assign,assignment]
    lambda settings: HashEmbedder(settings.embed_model))
MilvusVectorStore.from_settings = staticmethod(  # type: ignore[method-assign,assignment]
    lambda settings: HttpVectorStore(_VECTORS_URL))
