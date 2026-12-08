"""Documents' request-scoped dependencies (ruling R3.7): the artifact store
and object storage client, and the stage DAG resolver, all built in
lifespan. Moved out of `fdi.api.deps`."""

from typing import Annotated

from fastapi import Depends, Request
from minio import Minio

from fdi.infrastructure.storage.artifact_store import ArtifactStore
from fdi.modules.documents.pipeline.resolver import DagResolver


def get_store(request: Request) -> ArtifactStore:
    store: ArtifactStore = request.app.state.artifact_store
    return store


def get_minio(request: Request) -> Minio:
    client: Minio = request.app.state.minio
    return client


def get_resolver(request: Request) -> DagResolver:
    """The resolver built in lifespan from `REGISTRY.all()`.

    Built once, in lifespan, rather than per-request: the registry is
    populated once (when `fdi.workers.tasks` is imported) and does not
    change over the process lifetime, so re-resolving the topology on every
    request would be pure waste.
    """
    resolver: DagResolver = request.app.state.resolver
    return resolver


StoreDep = Annotated[ArtifactStore, Depends(get_store)]
ResolverDep = Annotated[DagResolver, Depends(get_resolver)]
