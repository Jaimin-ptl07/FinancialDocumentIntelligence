"""The app's route table: every module's routers, included in registration order.

`include_routers(app)` is what `fdi.main.create_app` calls; it includes every
router in the exact order the app always registered them (FastAPI matches in
that order, and the route-table freeze test records it), each at the prefix it
has today. `v1_router` is the versioned API, `/api/v1/`, one router module per
resource; `fdi.api.openapi` builds the frontend's OpenAPI
document from it alone.

Public by design (ADR-0002): the three /auth session routes, plus /health and
/ready for infrastructure probes. Everything else requires a valid access
token; the dependency rides the include, not each route, so a route added to a
gated router later is gated by default and has to opt OUT (the public router)
to be reachable anonymously.
"""

from fastapi import APIRouter, Depends, FastAPI

from fdi.api.routers.analytics import router as analytics_router
from fdi.api.routers.health import public_router
from fdi.api.routers.job_results import router as job_results_router
from fdi.modules.agents.routers.runs import router as agent_runs_router
from fdi.modules.audit.router import router as audit_events_router
from fdi.modules.companies.routers.companies import router as companies_router
from fdi.modules.companies.routers.entities import router as entities_router
from fdi.modules.companies.routers.erase import router as erase_router
from fdi.modules.companies.routers.workspaces import router as workspaces_router
from fdi.modules.documents.batch_router import router as batches_router
from fdi.modules.documents.router import (
    costing_router,
    intake_router,
    ping_router,
    processing_router,
    staleness_router,
)
from fdi.modules.documents.router import router as documents_router
from fdi.modules.documents.stopped_router import router as stopped_router
from fdi.modules.evaluation.routers.evals import router as evals_router
from fdi.modules.evaluation.routers.registry_eval import router as llm_registry_eval_router
from fdi.modules.extraction.routers.extractions import router as extractions_router
from fdi.modules.extraction.routers.schema_document import router as schema_document_router
from fdi.modules.extraction.routers.schemas import router as extraction_schemas_router
from fdi.modules.facts.router import router as financial_router
from fdi.modules.identity import require_access_token
from fdi.modules.identity.router import auth_router
from fdi.modules.jobs.router import router as jobs_router
from fdi.modules.llmops.router import gate_router as llm_registry_gate_router
from fdi.modules.llmops.router import router as llm_registry_router
from fdi.modules.research.routers.ask import router as ask_router
from fdi.modules.research.routers.conversations import router as conversations_router
from fdi.modules.research.routers.reports import router as reports_router
from fdi.modules.research.routers.research import router as research_router
from fdi.modules.retrieval.router import router as retrieval_router
from fdi.modules.retrieval.router import rt_router
from fdi.modules.retrieval.router import search_router as retrieval_search_router
from fdi.modules.usage.router import router as usage_router

v1_router = APIRouter(prefix="/api/v1")
v1_router.include_router(companies_router)
v1_router.include_router(reports_router)
v1_router.include_router(batches_router)
v1_router.include_router(processing_router)
v1_router.include_router(stopped_router)
v1_router.include_router(workspaces_router)
v1_router.include_router(extraction_schemas_router)
v1_router.include_router(extractions_router)
v1_router.include_router(retrieval_router)
v1_router.include_router(financial_router)
v1_router.include_router(agent_runs_router)
v1_router.include_router(conversations_router)
v1_router.include_router(research_router)
v1_router.include_router(usage_router)
v1_router.include_router(audit_events_router)
v1_router.include_router(llm_registry_router)
# R3.3: the eval routes sat between the drafts and the gate; they stay there.
v1_router.include_router(llm_registry_eval_router)
v1_router.include_router(llm_registry_gate_router)


def include_routers(app: FastAPI) -> None:
    """Include every router on `app`, in registration order.

    The public ones first: identity's /auth session routes, then /health and
    /ready (`fdi.api.routers.health`). Then the protected routes, which were
    once one router interleaved across modules (before the modular-monolith
    restructure), so
    each part is included where its routes sat: documents' /ping-job, jobs'
    GET /jobs, the app-level job status/result routes
    (`fdi.api.routers.job_results`), documents' staleness routes, evaluation's
    /eval and leaderboard, documents' intake, companies' DELETE
    /documents/{id}, documents' stage, artifact and cost routes, retrieval's
    /search and /retrieve/vector, companies' POST /entities/resolve,
    retrieval's entity/table/retrieve/graph routes, research's /ask,
    extraction's /schema and /schema/validate, the app-level
    /analytics (`fdi.api.routers.analytics`), documents' /costing, and last the
    versioned API (`v1_router`). All of them carry the same access-token gate.
    """
    app.include_router(auth_router)
    app.include_router(public_router)
    app.include_router(ping_router, dependencies=[Depends(require_access_token)])
    app.include_router(jobs_router, dependencies=[Depends(require_access_token)])
    app.include_router(job_results_router, dependencies=[Depends(require_access_token)])
    app.include_router(staleness_router, dependencies=[Depends(require_access_token)])
    app.include_router(evals_router, dependencies=[Depends(require_access_token)])
    app.include_router(intake_router, dependencies=[Depends(require_access_token)])
    app.include_router(erase_router, dependencies=[Depends(require_access_token)])
    app.include_router(documents_router, dependencies=[Depends(require_access_token)])
    app.include_router(retrieval_search_router, dependencies=[Depends(require_access_token)])
    app.include_router(entities_router, dependencies=[Depends(require_access_token)])
    app.include_router(rt_router, dependencies=[Depends(require_access_token)])
    app.include_router(ask_router, dependencies=[Depends(require_access_token)])
    app.include_router(schema_document_router, dependencies=[Depends(require_access_token)])
    app.include_router(analytics_router, dependencies=[Depends(require_access_token)])
    app.include_router(costing_router, dependencies=[Depends(require_access_token)])
    app.include_router(v1_router, dependencies=[Depends(require_access_token)])
