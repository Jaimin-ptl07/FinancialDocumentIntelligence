"""Jobs' Pydantic models: the 202 a queued request answers with, and a job's
status (cut out of `fdi.api.schemas`)."""

from pydantic import BaseModel

from fdi.modules.jobs.models import ApiJob


class JobAccepted(BaseModel):
    job_id: str
    correlation_id: str
    status: str


class JobView(BaseModel):
    """One job's status. Two sources share this view: a ping job (a stage
    run -- `artifact_*` set, `kind` None, status in the stage vocabulary)
    and an API job (T5 -- `kind` set, status queued/running/succeeded/
    failed). An API job's body is at GET /jobs/{id}/result once it
    succeeds; a failed one carries `error` and the `correlation_id` to
    report it with."""

    job_id: str
    status: str
    kind: str | None = None
    correlation_id: str | None = None
    artifact_key: str | None = None
    artifact_url: str | None = None
    error: str | None = None


class JobListView(BaseModel):
    jobs: list[JobView]


def api_job_view(job: ApiJob) -> JobView:
    return JobView(
        job_id=job.id,
        status=job.status,
        kind=job.kind,
        correlation_id=job.correlation_id,
        error=job.error,
    )
