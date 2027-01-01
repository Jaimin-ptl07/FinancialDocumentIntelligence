"""Documents' request-scoped dependencies (ruling R3.7): the artifact store
and object storage client, the stage DAG resolver and the step dispatcher, all built
in lifespan (`fdi.lifespan`)."""

from typing import Annotated

from fastapi import Depends, Request
from minio import Minio

from fdi.infrastructure.storage.artifact_store import ArtifactStore
from fdi.modules.documents.pipeline.resolver import DagResolver
from fdi.modules.documents.services.dispatching import StepDispatcher
from fdi.modules.documents.services.report_statuses import ReportStatuses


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


def get_dispatcher(request: Request) -> StepDispatcher:
    """What sends the steps a route has just committed. Only lifespan knows the task
    inside it: a route may not import `fdi.workers`."""
    dispatcher: StepDispatcher = request.app.state.dispatcher
    return dispatcher


def get_report_statuses(request: Request) -> ReportStatuses:
    statuses: ReportStatuses = request.app.state.report_statuses
    return statuses


StoreDep = Annotated[ArtifactStore, Depends(get_store)]
ResolverDep = Annotated[DagResolver, Depends(get_resolver)]
DispatcherDep = Annotated[StepDispatcher, Depends(get_dispatcher)]
ReportStatusesDep = Annotated[ReportStatuses, Depends(get_report_statuses)]
