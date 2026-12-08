"""The caller's API jobs: `GET /jobs` (T5), cut out of `fdi.api.routes`.

Unversioned, no prefix or tags, exactly as it was. `fdi.api.app` includes this
router between the routes before `/jobs` (`fdi.api.routes.head_router`) and the
app-level job status/result routes (`fdi.api.routers.job_results`, R15.1), so
the route table keeps its order.
"""

from fastapi import APIRouter, Query

from fdi.infrastructure.db.engine import SessionDep
from fdi.modules.identity import CurrentUserDep
from fdi.modules.jobs.repository import JobRepository
from fdi.modules.jobs.schemas import JobListView, api_job_view
from fdi.modules.jobs.service import JobKind

router = APIRouter()


@router.get("/jobs", response_model=JobListView)
async def list_jobs(
    session: SessionDep,
    user_id: CurrentUserDep,
    kind: JobKind | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
) -> JobListView:
    """The caller's own API jobs, newest first -- what a UI reloads to
    recover a job it lost track of. Never anyone else's."""
    jobs = await JobRepository(session).list_for_user(user_id, kind=kind, limit=limit)
    return JobListView(jobs=[api_job_view(job) for job in jobs])
