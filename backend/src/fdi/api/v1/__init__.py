"""The versioned API: `/api/v1/`, one router module per resource.

New resources land here rather than in the single all-routes module
(`fdi.api.routes`); moving the existing unversioned routes is Epic #17's.
`v1_router` is included by `fdi.api.app` behind the same access-token gate as
every other protected route."""

from fastapi import APIRouter

from fdi.modules.agents.routers.runs import router as agent_runs_router
from fdi.modules.audit.router import router as audit_events_router
from fdi.modules.companies.routers.companies import router as companies_router
from fdi.modules.companies.routers.workspaces import router as workspaces_router
from fdi.modules.evaluation.routers.registry_eval import router as llm_registry_eval_router
from fdi.modules.extraction.routers.extractions import router as extractions_router
from fdi.modules.extraction.routers.schemas import router as extraction_schemas_router
from fdi.modules.facts.router import router as financial_router
from fdi.modules.llmops.router import gate_router as llm_registry_gate_router
from fdi.modules.llmops.router import router as llm_registry_router
from fdi.modules.research.routers.conversations import router as conversations_router
from fdi.modules.research.routers.reports import router as reports_router
from fdi.modules.research.routers.research import router as research_router
from fdi.modules.retrieval.router import router as retrieval_router
from fdi.modules.usage.router import router as usage_router

v1_router = APIRouter(prefix="/api/v1")
v1_router.include_router(companies_router)
v1_router.include_router(reports_router)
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
