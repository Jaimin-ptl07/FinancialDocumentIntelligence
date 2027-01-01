"""A job's status and result: `GET /jobs/{job_id}` and `GET /jobs/{job_id}/result`
(T5): an app-level composition router (R15.1).

They stay at app level, not in jobs: the status falls back to a ping job (a
stage run, read through documents' repository and artifact store), and the
result is re-validated through the view of the module that owns the job's
kind (agents' `/ask`, evaluation's `/eval`, and extraction's retired `extract`
kind, whose old results -- like an old XBRL factsheet -- still open).
jobs sits below all of those. `fdi.api.router` includes this router right after
jobs' `GET /jobs`, so the route table keeps its order.
"""

from fastapi import APIRouter, HTTPException, Response

from fdi.core.config import get_settings
from fdi.infrastructure.db.engine import SessionDep
from fdi.modules.agents.schemas import AskResponse
from fdi.modules.documents import RegistryRepository, StoreDep, public_failure
from fdi.modules.evaluation.schemas import EvalResultView
from fdi.modules.extraction.schemas import ExtractDocumentView
from fdi.modules.identity import CurrentUserDep, is_admin
from fdi.modules.jobs import JobRepository, JobView, api_job_view

router = APIRouter()


@router.get("/jobs/{job_id}", response_model=JobView)
async def get_job(
    job_id: str, session: SessionDep, store: StoreDep, user_id: CurrentUserDep
) -> JobView:
    """An API job (T5) if the caller owns one with this id, else a ping job.

    Ownership is part of the lookup (`get_for_user`): someone else's job is
    a plain 404 -- the same answer as no job at all, so ids do not leak.
    """
    api_job = await JobRepository(session).get_for_user(job_id, user_id)
    if api_job is not None:
        return api_job_view(api_job)

    repo = RegistryRepository(session)
    if await repo.get_document(job_id) is None:
        raise HTTPException(status_code=404, detail=f"job {job_id} not found")

    run = await repo.latest_run(job_id, "ping")
    if run is None:
        # The document exists but the worker has not yet created a stage_run for
        # it -- these tests do not run the worker, so this is the steady state
        # right after `/ping-job` returns 202.
        return JobView(
            job_id=job_id, status="queued", artifact_key=None, artifact_url=None, error=None
        )

    artifact_url = None
    if run.artifact_key:
        artifact_url = await store.presigned_get_url(
            run.artifact_key, ttl_seconds=get_settings().artifact_url_ttl_seconds
        )

    return JobView(
        job_id=job_id,
        status=run.status,
        artifact_key=run.artifact_key,
        artifact_url=artifact_url,
        error=run.failure if await is_admin(session, user_id) else public_failure(
            run.status, run.stage_name, run.error_kind, run.attempt),
    )


@router.get("/jobs/{job_id}/result", response_model=None)
async def get_job_result(job_id: str, session: SessionDep, user_id: CurrentUserDep) -> object:
    """A succeeded API job's body -- exactly what its route used to return
    inline, re-validated through the same view so the shape is unchanged.
    409 until the job has succeeded (poll GET /jobs/{id} for why not)."""
    job = await JobRepository(session).get_for_user(job_id, user_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"job {job_id} not found")
    if job.status != "succeeded":
        raise HTTPException(
            status_code=409, detail=f"job {job_id} has no result: it is {job.status}"
        )
    if job.kind == "ask":
        return AskResponse.model_validate(job.result)
    if job.kind == "extract":
        return ExtractDocumentView.model_validate(job.result)
    if job.kind == "eval":
        return EvalResultView.model_validate(job.result)
    if job.params.get("format") == "xbrl":
        return Response(content=str(job.result), media_type="application/xml")
    return job.result
