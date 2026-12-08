"""`/api/v1/extractions` and Extracted values (S3).

* `POST /extractions/plan` -- which Field x Report pairs a run would read
  now and why; nothing is read (what the S8 Extraction agent asks first).
* `POST /extractions` -- queue an Extraction run (a T5 job, admitted under
  the T7 job quota like every expensive request). 202 with the run id.
  `use_draft: true` runs the schema's current draft as a dry run (#87,
  ADR-0023): its values are shown on the run, never used as authoritative.
* `GET /extractions[/{id}]` -- the caller's runs: status, per-Report
  progress, counts by outcome, summary counts (filled / missing / low
  confidence); filter by `schema_id`, `schema_version`, `use_draft`.
* `GET /extractions/compare?run_a=&run_b=` -- two runs Field by Field.
* `POST /extractions/{id}/retry` -- a new run covering only what failed.
* `GET /extractions/{id}/results[?format=csv]` -- Reports x Fields.
* `GET /extractions/{id}/export?format=csv|xlsx` -- the results as a file.
* `GET /extractions/{id}/reports/{doc_id}/record` -- one Report in the
  extraction-record shape `score_pipeline.py --extraction` reads.
* `GET /reports/{doc_id}/extracted-values` -- what is known for a Report
  under a schema version, whoever's runs read it (Public filings, #16).
* `POST /extracted-values/{id}/review` -- accept or correct a value; the
  value as read is kept beside the correction.

Runs are visible only to the Invitee who started them (another Invitee's run
is a 404, like a job). Everything goes through `ExtractionService`.
"""

from __future__ import annotations

import contextlib
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, Field

from fdi.api.extraction_deps import ExtractorClientDep
from fdi.api.job_submit import submit_job
from fdi.api.jobs_deps import JobDispatcherDep, RateLimitsDep
from fdi.api.llmops_deps import LlmRegistryDep
from fdi.core.extraction_schema import SchemaInputError
from fdi.infrastructure.db.engine import SessionDep
from fdi.modules.audit.dependencies import audited
from fdi.modules.audit.domain.events import ActorKind, AuditPath
from fdi.modules.audit.repositories.events import record_audit
from fdi.modules.audit.repositories.log import company_of_read, schema_name
from fdi.modules.identity import CurrentUserDep
from fdi.observability.correlation import CorrelationIdDep
from fdi.pipeline.extraction_runs import (
    CompareValue,
    CompareView,
    DraftValue,
    ExtractionService,
    NothingToRetry,
    PlanView,
    ReadNotFound,
    ReportNotFound,
    ResultTable,
    ReviewView,
    RunNotFound,
    RunRejected,
    RunView,
    ValueView,
)
from fdi.pipeline.extraction_schemas import SchemaNotFound, VersionNotFound

router = APIRouter(tags=["extractions"])



# -- bodies -----------------------------------------------------------------


class ExtractionIn(BaseModel):
    schema_id: str
    version: int | None = Field(
        default=None, ge=1,
        description="The published version to run. Default: the latest. Not with use_draft.")
    use_draft: bool = Field(
        default=False,
        description="Run the schema's current draft as a dry run (owner only). The draft "
                    "is frozen into the run; its values are never authoritative.")
    report_ids: list[str] = Field(min_length=1, max_length=50)
    field_ids: list[str] | None = Field(
        default=None, description="Default: every Field of the version."
    )
    force_field_ids: list[str] = Field(
        default=[], description="Fields to read again even when their value is fresh."
    )


class ReviewIn(BaseModel):
    action: Literal["accepted", "corrected", "rejected"] = Field(
        description="accepted: the value as read is right; corrected: `value` replaces it; "
                    "rejected: it is wrong and nothing replaces it.")
    value: object = None
    note: str = Field(default="", max_length=4000)


# -- responses --------------------------------------------------------------


class RunAccepted(BaseModel):
    run_id: str
    job_id: str
    correlation_id: str
    status: str


class RunReportOut(BaseModel):
    doc_id: str
    status: str
    counts: dict[str, int]
    error: str | None


class RunSummaryOut(BaseModel):
    filled: int = Field(description="Fields read with a value (derived Fields excluded).")
    missing: int = Field(description="Fields with no value: not in the Report, failed, "
                                     "or not read yet.")
    low_confidence: int = Field(description="Filled, but under the review threshold.")
    reports: int
    reports_done: int


class RunOut(BaseModel):
    id: str
    schema_id: str
    version: int | None = Field(description="None for a draft run.")
    is_draft: bool
    draft_revision: int | None
    draft_base_version: int | None
    status: str
    field_ids: list[str] | None
    forced_field_ids: list[str]
    counts: dict[str, int]
    reports: list[RunReportOut]
    retry_of: str | None
    job_id: str | None
    error: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    duration_seconds: float | None
    started_by: str
    started_by_email: str | None
    summary: RunSummaryOut


class RunListOut(BaseModel):
    runs: list[RunOut]


class PlanCellOut(BaseModel):
    doc_id: str
    field_id: str
    action: str
    reason: str


class PlanOut(BaseModel):
    schema_id: str
    version: int | None = Field(description="None for a plan of the draft.")
    is_draft: bool
    to_extract: int
    summary: dict[str, int]
    cells: list[PlanCellOut]


class ReviewOut(BaseModel):
    action: str
    value: object
    note: str
    user_id: str
    created_at: datetime


class ValueOut(BaseModel):
    field_id: str
    status: str
    value: object
    value_as_read: object
    confidence: float | None
    basis: str | None
    read_id: str | None
    provenance: dict[str, object]
    problems: list[str]
    review: ReviewOut | None
    derived_from: list[str]
    missing_inputs: list[str]
    error: str | None
    read_at: datetime | None
    stale: bool


class ColumnOut(BaseModel):
    field_id: str
    name: str
    tag: str | None
    origin: str
    data_type: str
    unit: str | None


class ReportRowOut(BaseModel):
    doc_id: str
    doc_key: str | None
    fiscal_year: str | None
    company_id: str | None
    values: list[ValueOut]


class ResultTableOut(BaseModel):
    schema_id: str
    version: int | None = Field(description="None for a draft run's results.")
    is_draft: bool
    columns: list[ColumnOut]
    rows: list[ReportRowOut]


class CompareValueOut(BaseModel):
    value: object
    status: str
    confidence: float | None
    read_id: str | None


class CompareCellOut(BaseModel):
    doc_id: str
    change: Literal["changed", "new", "lost", "unchanged"]
    a: CompareValueOut | None
    b: CompareValueOut | None


class CompareFieldOut(BaseModel):
    key: str
    name: str
    tag: str | None
    field_id_a: str | None
    field_id_b: str | None
    matched_by: Literal["field_id", "tag"] | None
    counts: dict[str, int]
    cells: list[CompareCellOut]


class CompareReportOut(BaseModel):
    doc_id: str
    doc_key: str | None
    fiscal_year: str | None
    company_id: str | None


class CompareOut(BaseModel):
    run_a: RunOut
    run_b: RunOut
    reports: list[CompareReportOut]
    reports_only_in_a: list[str]
    reports_only_in_b: list[str]
    totals: dict[str, int]
    fields: list[CompareFieldOut]


class ReviewListOut(BaseModel):
    reviews: list[ReviewOut]


# -- mapping ----------------------------------------------------------------


def _run_out(r: RunView) -> RunOut:
    duration = (
        (r.finished_at - r.started_at).total_seconds()
        if r.started_at is not None and r.finished_at is not None else None
    )
    return RunOut(
        id=r.id, schema_id=r.schema_id, version=r.version, is_draft=r.is_draft,
        draft_revision=r.draft_revision, draft_base_version=r.draft_base_version,
        status=r.status,
        field_ids=None if r.field_ids is None else list(r.field_ids),
        forced_field_ids=list(r.forced_field_ids), counts=dict(r.counts),
        reports=[RunReportOut(doc_id=p.doc_id, status=p.status, counts=dict(p.counts),
                              error=p.error) for p in r.reports],
        retry_of=r.retry_of, job_id=r.api_job_id, error=r.error, created_at=r.created_at,
        started_at=r.started_at, finished_at=r.finished_at, duration_seconds=duration,
        started_by=r.user_id, started_by_email=r.started_by_email,
        summary=RunSummaryOut(
            filled=r.summary.filled, missing=r.summary.missing,
            low_confidence=r.summary.low_confidence, reports=r.summary.reports,
            reports_done=r.summary.reports_done,
        ),
    )


def _compare_value_out(v: CompareValue | None) -> CompareValueOut | None:
    if v is None:
        return None
    return CompareValueOut(value=v.value, status=v.status, confidence=v.confidence,
                           read_id=v.read_id)


def _compare_out(c: CompareView) -> CompareOut:
    return CompareOut(
        run_a=_run_out(c.run_a), run_b=_run_out(c.run_b),
        reports=[CompareReportOut(doc_id=r.doc_id, doc_key=r.doc_key,
                                  fiscal_year=r.fiscal_year, company_id=r.company_id)
                 for r in c.reports],
        reports_only_in_a=list(c.reports_only_in_a),
        reports_only_in_b=list(c.reports_only_in_b),
        totals=dict(c.totals),
        fields=[CompareFieldOut(
            key=f.key, name=f.name, tag=f.tag, field_id_a=f.field_id_a,
            field_id_b=f.field_id_b,
            matched_by=f.matched_by,
            counts=dict(f.counts),
            cells=[CompareCellOut(doc_id=x.doc_id, change=x.change,
                                  a=_compare_value_out(x.a), b=_compare_value_out(x.b))
                   for x in f.cells],
        ) for f in c.fields],
    )


def _review_out(r: ReviewView | None) -> ReviewOut | None:
    if r is None:
        return None
    return ReviewOut(action=r.action, value=r.value, note=r.note, user_id=r.user_id,
                     created_at=r.created_at)


def _value_out(v: ValueView) -> ValueOut:
    return ValueOut(
        field_id=v.field_id, status=v.status, value=v.value, value_as_read=v.value_as_read,
        confidence=v.confidence, basis=v.basis, read_id=v.read_id,
        provenance=dict(v.provenance), problems=list(v.problems),
        review=_review_out(v.review), derived_from=list(v.derived_from),
        missing_inputs=list(v.missing_inputs), error=v.error, read_at=v.read_at,
        stale=v.stale,
    )


def _table_out(t: ResultTable) -> ResultTableOut:
    return ResultTableOut(
        schema_id=t.schema_id, version=t.version, is_draft=t.is_draft,
        columns=[ColumnOut(field_id=c.field_id, name=c.name, tag=c.tag, origin=c.origin,
                           data_type=c.data_type, unit=c.unit) for c in t.columns],
        rows=[ReportRowOut(doc_id=r.doc_id, doc_key=r.doc_key, fiscal_year=r.fiscal_year,
                           company_id=r.company_id, values=[_value_out(v) for v in r.values])
              for r in t.rows],
    )


def _plan_out(p: PlanView) -> PlanOut:
    return PlanOut(
        schema_id=p.schema_id, version=p.version, is_draft=p.is_draft,
        to_extract=sum(1 for c in p.cells if c.action == "extract"),
        summary=dict(p.summary),
        cells=[PlanCellOut(doc_id=c.doc_id, field_id=c.field_id, action=c.action,
                           reason=c.reason) for c in p.cells],
    )


def _service(request: Request, session: SessionDep, user_id: str) -> ExtractionService:
    max_reports = getattr(request.app.state, "extraction_run_max_reports", 10)
    return ExtractionService(session, user_id, max_reports=max_reports)


async def _call[T](op: Callable[[], Awaitable[T]]) -> T:
    try:
        return await op()
    except (RunNotFound, ReportNotFound, ReadNotFound, SchemaNotFound,
            VersionNotFound) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except (NothingToRetry, DraftValue) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except (RunRejected, SchemaInputError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


def _require_extractor(client: object) -> None:
    if client is None:
        raise HTTPException(
            status_code=503,
            detail="extraction is not configured: missing extractor_client "
                   "(set FDI_GPT_ENDPOINT/FDI_GPT_KEY)",
        )


# -- runs -------------------------------------------------------------------


@router.post("/extractions/plan", response_model=PlanOut)
async def plan_extraction(
    payload: ExtractionIn, request: Request, session: SessionDep,
    extractor_client: ExtractorClientDep, registry: LlmRegistryDep, user_id: CurrentUserDep,
) -> PlanOut:
    """Which Field x Report pairs a run started now would read, and why
    (missing, definition_changed, prompt/retrieval/model changed, forced,
    previously_failed) -- the rest would be reused for free."""
    _require_extractor(extractor_client)
    service = _service(request, session, user_id)
    # Registry R5: the live `extract_unit` prompt and `extract.field` model,
    # as a run started now pins them -- once per request.
    pinned = await registry.pin() if registry is not None else None
    plan = await _call(lambda: service.plan(
        schema_id=payload.schema_id, version=payload.version,
        report_ids=payload.report_ids, field_ids=payload.field_ids,
        forced_field_ids=payload.force_field_ids, client=extractor_client,
        use_draft=payload.use_draft, pinned=pinned,
    ))
    return _plan_out(plan)


def _run_audit(
    session: SessionDep, user_id: str, *, schema_id: str, version: int | None,
    report_ids: list[str], field_ids: list[str] | None, retry_of: str | None = None,
    use_draft: bool = False,
) -> Callable[[str, str], Awaitable[None]]:
    """The Audit event of a run being queued, written beside its job row. A
    draft run is the same action, with `details.use_draft`."""

    async def write(run_id: str, job_id: str) -> None:
        name = await schema_name(session, schema_id) or schema_id
        which = (f"the draft of {name} (dry run)" if use_draft
                 else f"{name} v{version}" if version is not None else f"{name} (latest)")
        record_audit(
            session, action="extraction_run.retried" if retry_of else "extraction_run.started",
            path=AuditPath.EXTRACTION, subject_type="extraction_run", subject_id=run_id,
            user_id=user_id, actor_kind=ActorKind.USER,
            summary=(f"{'retried' if retry_of else 'started'} an Extraction run of {which} "
                     f"over {len(report_ids)} Report(s)"),
            details={"schema_id": schema_id, "version": version, "use_draft": use_draft,
                     "report_ids": report_ids, "field_ids": field_ids, "retry_of": retry_of,
                     "job_id": job_id},
        )

    return write


@router.post("/extractions", response_model=RunAccepted, status_code=status.HTTP_202_ACCEPTED)
@audited("extraction_run.started")
async def create_extraction(
    payload: ExtractionIn, request: Request, response: Response, session: SessionDep,
    extractor_client: ExtractorClientDep, dispatcher: JobDispatcherDep,
    limits: RateLimitsDep, user_id: CurrentUserDep, correlation_id: CorrelationIdDep,
) -> RunAccepted:
    """Queue an Extraction run. Only Fields whose value is missing or out of
    date cost a model call; poll `GET /extractions/{run_id}`."""
    _require_extractor(extractor_client)
    service = _service(request, session, user_id)
    return await _start(
        service, session=session, dispatcher=dispatcher, limits=limits,
        response=response, user_id=user_id, correlation_id=correlation_id,
        create=lambda: service.create_run(
            schema_id=payload.schema_id, version=payload.version,
            report_ids=payload.report_ids, field_ids=payload.field_ids,
            forced_field_ids=payload.force_field_ids, use_draft=payload.use_draft,
        ),
        audit=_run_audit(session, user_id, schema_id=payload.schema_id,
                         version=payload.version, report_ids=list(payload.report_ids),
                         field_ids=payload.field_ids, use_draft=payload.use_draft),
    )


async def _start(
    service: ExtractionService,
    *,
    session: SessionDep,
    dispatcher: JobDispatcherDep,
    limits: RateLimitsDep,
    response: Response,
    user_id: str,
    correlation_id: str,
    create: Callable[[], Awaitable[str]],
    audit: Callable[[str, str], Awaitable[None]],
) -> RunAccepted:
    """Validate and record the run FIRST (so a refusal costs no quota), then
    admit and queue its job -- and its Audit event -- in the same
    transaction."""
    run_id = await _call(create)

    async def attach(job_id: str) -> None:
        await service.attach_job(run_id, job_id)
        await audit(run_id, job_id)

    try:
        accepted = await submit_job(
            session, dispatcher, limits, response, user_id=user_id, kind="extraction",
            params={"run_id": run_id}, correlation_id=correlation_id,
            before_commit=attach,
        )
    except Exception:
        # Refused before commit (e.g. 429): the run row rolls back with the
        # job. Committed but never published: fail the run too, or it reads
        # `queued` forever and can never be retried. Best effort -- the
        # original error is what the caller must see.
        with contextlib.suppress(Exception):
            await session.rollback()
            await service.mark_unqueued(run_id, "the run could not be queued")
            await session.commit()
        raise
    return RunAccepted(run_id=run_id, job_id=accepted.job_id,
                       correlation_id=accepted.correlation_id, status=accepted.status)


@router.get("/extractions", response_model=RunListOut)
async def list_extractions(
    request: Request, session: SessionDep, user_id: CurrentUserDep,
    limit: int = Query(default=20, ge=1, le=100), offset: int = Query(default=0, ge=0),
    schema_id: str | None = Query(default=None, description="Only this schema's runs."),
    schema_version: int | None = Query(
        default=None, ge=1, description="Only runs of this published version."),
    use_draft: bool | None = Query(
        default=None, description="true: only draft runs; false: only published runs."),
) -> RunListOut:
    """The caller's runs, newest first, each with its summary counts
    (filled / missing / low confidence, Reports covered and done)."""
    service = _service(request, session, user_id)
    return RunListOut(runs=[_run_out(r) for r in await service.list_runs(
        limit=limit, offset=offset, schema_id=schema_id, version=schema_version,
        is_draft=use_draft,
    )])


@router.get("/extractions/compare", response_model=CompareOut)
async def compare_extractions(
    request: Request, session: SessionDep, user_id: CurrentUserDep,
    run_a: str = Query(description="The baseline run (e.g. v5)."),
    run_b: str = Query(description="The run to judge against it (e.g. v6, or the draft)."),
) -> CompareOut:
    """Run A against run B, Field by Field, over the Reports both covered:
    per Field and Report `changed`, `new` (only B found a value), `lost`
    (only A did) or `unchanged`, with counts. Fields match by their stable
    Field id, else by tag when the tag is unique on both sides
    (`fdi.core.extraction_compare`). Values compare as read. A read: not
    audited."""
    service = _service(request, session, user_id)
    return _compare_out(await _call(lambda: service.compare(run_a, run_b)))


@router.get("/extractions/{run_id}", response_model=RunOut)
async def get_extraction(
    run_id: str, request: Request, session: SessionDep, user_id: CurrentUserDep
) -> RunOut:
    service = _service(request, session, user_id)
    return _run_out(await _call(lambda: service.run_view(run_id)))


@router.post("/extractions/{run_id}/retry", response_model=RunAccepted,
             status_code=status.HTTP_202_ACCEPTED)
@audited("extraction_run.retried")
async def retry_extraction(
    run_id: str, request: Request, response: Response, session: SessionDep,
    extractor_client: ExtractorClientDep, dispatcher: JobDispatcherDep,
    limits: RateLimitsDep, user_id: CurrentUserDep, correlation_id: CorrelationIdDep,
) -> RunAccepted:
    """A new run reading only the Fields this run failed to read (409 when
    nothing failed). Their failed reads are retried automatically."""
    _require_extractor(extractor_client)
    service = _service(request, session, user_id)
    spec = await _call(lambda: service.retry_spec(run_id))
    return await _start(
        service, session=session, dispatcher=dispatcher, limits=limits,
        response=response, user_id=user_id, correlation_id=correlation_id,
        create=lambda: service.create_run(
            schema_id=spec.schema_id, version=spec.version, report_ids=spec.doc_ids,
            field_ids=spec.field_ids, retry_of=run_id, snapshot=spec.draft_snapshot,
        ),
        audit=_run_audit(session, user_id, schema_id=spec.schema_id, version=spec.version,
                         report_ids=list(spec.doc_ids), field_ids=list(spec.field_ids),
                         retry_of=run_id, use_draft=spec.draft_snapshot is not None),
    )


@router.get("/extractions/{run_id}/results", response_model=None,
            responses={200: {"model": ResultTableOut,
                             "description": "Reports x Fields, or `format=csv`."}})
async def extraction_results(
    run_id: str, request: Request, session: SessionDep, user_id: CurrentUserDep,
    fmt: Literal["json", "csv"] = Query(default="json", alias="format"),
) -> ResultTableOut | Response:
    """Reports x Fields. `format=csv` downloads it: one row per Report, one
    column per Field, effective values (a correction wins)."""
    service = _service(request, session, user_id)
    table = await _call(lambda: service.results(run_id))
    if fmt == "csv":
        return Response(
            content=ExtractionService.to_csv(table), media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="extraction-{run_id}.csv"'},
        )
    return _table_out(table)


XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@router.get("/extractions/{run_id}/export", response_model=None,
            responses={200: {"description": "The run's results as CSV or XLSX.",
                             "content": {"text/csv": {}, XLSX_MEDIA_TYPE: {}}}})
async def export_extraction(
    run_id: str, request: Request, session: SessionDep, user_id: CurrentUserDep,
    fmt: Literal["csv", "xlsx"] = Query(default="csv", alias="format"),
) -> Response:
    """The run's results (Reports x Fields, effective values) as a file. Text
    cells are guarded against spreadsheet formula injection; numbers stay
    numbers. A draft run's file says so in its name. A read: not audited."""
    service = _service(request, session, user_id)
    table = await _call(lambda: service.results(run_id))
    stem = f"extraction-{run_id}{'-draft' if table.is_draft else ''}"
    if fmt == "xlsx":
        return Response(
            content=ExtractionService.to_xlsx(table), media_type=XLSX_MEDIA_TYPE,
            headers={"Content-Disposition": f'attachment; filename="{stem}.xlsx"'},
        )
    return Response(
        content=ExtractionService.to_csv(table), media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{stem}.csv"'},
    )


@router.get("/extractions/{run_id}/reports/{doc_id}/record", response_model=None)
async def extraction_record(
    run_id: str, doc_id: str, request: Request, session: SessionDep, user_id: CurrentUserDep
) -> dict[str, object]:
    """One Report of a run as an extraction record -- feed it to
    `scripts/score_pipeline.py --extraction` to score it."""
    service = _service(request, session, user_id)
    return await _call(lambda: service.extraction_record(run_id, doc_id))


# -- Extracted values ---------------------------------------------------------


@router.get("/reports/{doc_id}/extracted-values", response_model=ResultTableOut)
async def report_extracted_values(
    doc_id: str, request: Request, session: SessionDep, user_id: CurrentUserDep,
    extractor_client: ExtractorClientDep, registry: LlmRegistryDep,
    schema_id: str = Query(), version: int | None = Query(default=None, ge=1),
) -> ResultTableOut:
    """Every Field of a schema version for one Report: the latest value read
    with the Field's current definition (`stale` once the engine has moved
    on), `not_extracted` when none exists yet, derived Fields computed."""
    service = _service(request, session, user_id)
    # Registry R5: stale against the live `extract_unit` prompt and
    # `extract.field` model (what a run started now pins), never the
    # client's own model id -- once per request.
    pinned = await registry.pin() if registry is not None else None
    table = await _call(lambda: service.report_values(
        doc_id, schema_id=schema_id, version=version, client=extractor_client,
        pinned=pinned,
    ))
    return _table_out(table)


@router.post("/extracted-values/{read_id}/review", response_model=ValueOut)
@audited("extracted_value.reviewed")
async def review_value(
    read_id: str, payload: ReviewIn, request: Request, session: SessionDep,
    user_id: CurrentUserDep,
) -> ValueOut:
    """Accept or correct one Extracted value. The value as read is never
    changed; the review is recorded beside it with who and when. A value
    only a draft run read is a 409: a dry run is never reviewed."""
    service = _service(request, session, user_id)
    value = await _call(lambda: service.review(
        read_id, action=payload.action, value=payload.value, note=payload.note
    ))
    record_audit(
        session, action="extracted_value.reviewed", path=AuditPath.EXTRACTION,
        subject_type="extracted_value", subject_id=read_id,
        company_id=await company_of_read(session, read_id), user_id=user_id,
        actor_kind=ActorKind.USER,
        summary=f"{payload.action} an "
                f"Extracted value",
        details={"review": payload.action, "value": payload.value, "note": payload.note},
    )
    await session.commit()
    return _value_out(value)


@router.get("/extracted-values/{read_id}/reviews", response_model=ReviewListOut)
async def value_reviews(
    read_id: str, request: Request, session: SessionDep, user_id: CurrentUserDep
) -> ReviewListOut:
    service = _service(request, session, user_id)
    reviews = await _call(lambda: service.read_history(read_id))
    return ReviewListOut(reviews=[r for v in reviews if (r := _review_out(v)) is not None])
