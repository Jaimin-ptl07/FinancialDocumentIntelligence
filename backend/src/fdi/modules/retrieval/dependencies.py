"""Retrieval's request-scoped dependencies (ruling R3.7): the embedder, the
vector store and the graph store, all built in lifespan. Moved out of
`fdi.api.deps`."""

from typing import Annotated

from fastapi import Depends, Request

from fdi.modules.retrieval.ports.embeddings import EmbeddingClient
from fdi.modules.retrieval.ports.graph import GraphStore
from fdi.modules.retrieval.ports.vector import VectorStore


def get_embedder(request: Request) -> EmbeddingClient | None:
    embedder: EmbeddingClient | None = request.app.state.embedder
    return embedder


def get_vector_store(request: Request) -> VectorStore | None:
    vector_store: VectorStore | None = request.app.state.vector_store
    return vector_store


def get_graph_store(request: Request) -> GraphStore:
    graph_store: GraphStore = request.app.state.graph_store
    return graph_store


EmbedderDep = Annotated[EmbeddingClient | None, Depends(get_embedder)]
VectorStoreDep = Annotated[VectorStore | None, Depends(get_vector_store)]
GraphStoreDep = Annotated[GraphStore, Depends(get_graph_store)]
