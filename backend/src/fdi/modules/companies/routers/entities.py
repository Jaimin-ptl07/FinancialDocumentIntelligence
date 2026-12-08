"""`POST /entities/resolve`: corpus-level cross-document entity resolution.

Moved out of `fdi.api.routes`' `router` (R11.2, Task 11). The composition root
includes it at the same position, between retrieval's `search_router`
(`/search`, `/retrieve/vector`) and retrieval's `rt_router`
(`/entities/{doc_key}/timeline` .. `/documents/{doc_id}/graph/reading-order`;
both in `fdi.modules.retrieval.router` since Task 14), behind the same
access-token gate."""

from fastapi import APIRouter

from fdi.infrastructure.db.engine import SessionDep
from fdi.modules.companies.dependencies import EntityThresholdDep
from fdi.modules.companies.schemas import EntitiesView, EntityResolveRequest
from fdi.modules.companies.services.crossdoc import resolve_entities
from fdi.modules.documents import StoreDep

router = APIRouter()


# --------------------------------------------------------------------------
# Task 6 (SP-16): POST /entities/resolve -- cross-document entity resolution.
# --------------------------------------------------------------------------


@router.post("/entities/resolve", response_model=EntitiesView)
async def resolve_entities_route(
    body: EntityResolveRequest,
    session: SessionDep,
    store: StoreDep,
    default_threshold: EntityThresholdDep,
) -> EntitiesView:
    """Corpus-level cross-document entity resolution (on-demand, task-free like
    /search). Clusters documents on embedding similarity and returns entity
    records; body `threshold` overrides the configured default for this call.
    """
    threshold = body.threshold if body.threshold is not None else default_threshold
    result = await resolve_entities(session=session, store=store, threshold=threshold)
    return EntitiesView.model_validate(result)
