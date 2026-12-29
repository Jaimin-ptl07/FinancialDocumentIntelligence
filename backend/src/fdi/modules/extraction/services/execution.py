"""Executing an Extraction run (the worker): `execute_run` runs it Report by
Report to a terminal status under the at-least-once contract in
`fdi.modules.extraction.services.runs`' docstring, and the `extraction` API job
that calls it. Cut out of `fdi.modules.extraction.services.runs`;
bodies verbatim. Also what is left of the retired `extract` and `factsheet`
jobs: a refusal (`_retired`)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from typing import TYPE_CHECKING, Protocol

import structlog
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from fdi.infrastructure.storage.artifact_store import ArtifactStore
from fdi.modules.documents import DocumentRepository
from fdi.modules.extraction.repository import ExtractionRepository
from fdi.modules.extraction.services.extractor.orchestrator import EngineField, extract_fields
from fdi.modules.extraction.services.extractor.prompting import ExtractContext, ExtractorClient
from fdi.modules.extraction.services.views import (
    TERMINAL,
    EngineDeps,
    RunNotFound,
    run_definition,
    to_engine_fields,
)
from fdi.modules.jobs import JobHandlerRegistry, JobRef, JobRejected, LeaseLost
from fdi.modules.retrieval import EmbeddingClient, VectorStore
from fdi.observability import tracing

if TYPE_CHECKING:
    from fdi.modules.llmops import LlmRegistry

log = structlog.get_logger(__name__)


# -- execution (the worker) ------------------------------------------------------


async def execute_run(
    run_id: str,
    *,
    session_factory: async_sessionmaker[AsyncSession],
    deps: EngineDeps,
    api_job_id: str | None = None,
    correlation_id: str | None = None,
) -> dict[str, object]:
    """Run `run_id` to a terminal status and return its summary (the job's
    result). See the module docstring for the redelivery contract.

    One `extraction.run` span (LLM observability O4, spec §5.6): a trace root
    when the worker runs it -- `extraction.run` in Langfuse, its session the
    run -- and a child of the tool call when an agent's `run_extraction`
    does. Its `extract.field` model calls hang under it."""
    user_id: str | None = None
    draft: bool | None = None
    async with session_factory() as s:
        found = await ExtractionRepository(s).get_run(run_id)
        if found is not None:
            user_id, draft = found.user_id, bool(found.is_draft)
        await s.rollback()
    if deps.pinned is None and deps.registry is not None:
        deps = replace(deps, pinned=await deps.registry.pin())  # once per run
    with (tracing.bind(extraction_run_id=run_id, correlation_id=correlation_id,
                       user_id=user_id),
          tracing.span("extraction.run", {"fdi.draft": draft}) as span):
        summary = await _execute_run(run_id, session_factory=session_factory, deps=deps,
                                     api_job_id=api_job_id, correlation_id=correlation_id)
        tracing.set_attributes(span, {"fdi.status": str(summary.get("status") or "")})
        return summary


async def _execute_run(
    run_id: str,
    *,
    session_factory: async_sessionmaker[AsyncSession],
    deps: EngineDeps,
    api_job_id: str | None,
    correlation_id: str | None,
) -> dict[str, object]:
    async with session_factory() as s:
        repo = ExtractionRepository(s)
        run = await repo.get_run(run_id)
        if run is None:
            raise RunNotFound(f"extraction run {run_id} not found")
        if run.status in TERMINAL:
            return {"run_id": run_id, "status": run.status, "counts": dict(run.counts)}
        view = await run_definition(s, run)
        selected = list(run.field_ids or [f.field_id for f in view.fields])
        forced = set(run.forced_field_ids)
        reports = [(r.doc_id, r.status) for r in await repo.run_reports(run_id)]
        run_user = run.user_id
        await repo.set_run_status(run_id, status="running", started=run.started_at is None)
        await s.commit()

    engine_fields = to_engine_fields(view, selected)
    derived_ids = [f.field_id for f in view.fields
                   if f.field_id in set(selected) and f.origin == "derived"]
    totals: dict[str, int] = {}
    report_statuses: list[str] = []
    for doc_id, status in reports:
        if status in TERMINAL:
            report_statuses.append(status)
            continue
        try:
            status, counts, error = await _execute_report(
                run_id, doc_id, session_factory=session_factory, deps=deps,
                fields=engine_fields, derived_ids=derived_ids, forced=forced,
                api_job_id=api_job_id, correlation_id=correlation_id, user_id=run_user,
            )
        except LeaseLost:
            raise  # another worker runs this now: record nothing over it
        except Exception as exc:  # noqa: BLE001 - one Report must not sink the run
            log.exception("extraction_run.report_crashed", run_id=run_id, doc_id=doc_id)
            status, counts, error = "failed", {}, f"{type(exc).__name__}: {exc}"
        deps.still_ours()
        async with session_factory() as s:
            await ExtractionRepository(s).set_report_status(
                run_id, doc_id, status=status, counts=counts, error=error
            )
            await s.commit()
        report_statuses.append(status)
        for k, v in counts.items():
            totals[k] = totals.get(k, 0) + v

    deps.still_ours()
    async with session_factory() as s:
        repo = ExtractionRepository(s)
        if not report_statuses or all(st == "failed" for st in report_statuses):
            final = "failed"
        elif all(st == "succeeded" for st in report_statuses):
            final = "succeeded"
        else:
            final = "partial"
        # Totals over EVERY Report, including ones a previous delivery finished.
        all_totals: dict[str, int] = {}
        for r in await repo.run_reports(run_id):
            for k, v in r.counts.items():
                all_totals[k] = all_totals.get(k, 0) + v
        await repo.set_run_status(run_id, status=final, counts=all_totals, finished=True)
        await s.commit()
    log.info("extraction_run.finished", run_id=run_id, status=final, counts=all_totals)
    return {"run_id": run_id, "status": final, "counts": all_totals}


async def _execute_report(
    run_id: str,
    doc_id: str,
    *,
    session_factory: async_sessionmaker[AsyncSession],
    deps: EngineDeps,
    fields: Sequence[EngineField],
    derived_ids: Sequence[str],
    forced: set[str],
    api_job_id: str | None,
    correlation_id: str | None,
    user_id: str | None = None,
) -> tuple[str, dict[str, int], str | None]:
    async with session_factory() as s:
        repo = ExtractionRepository(s)
        await repo.set_report_status(run_id, doc_id, status="running", counts={})
        await s.commit()
        doc = await DocumentRepository(s).get(doc_id)
        if doc is None or doc.doc_key is None or doc.version is None:
            return "failed", {}, "the report no longer exists"
        # Forced Fields this run already re-read (a lost delivery) are not
        # forced again: the redelivery must not pay twice.
        already = {
            r.field_id for r in await repo.live_reads([doc_id], sorted(forced))
            if r.run_id == run_id
        }
        ctx = ExtractContext(
            session=s, store=deps.store, embedder=deps.embedder,
            vector_store=deps.vector_store, doc_id=doc_id, doc_key=doc.doc_key,
            version=doc.version, correlation_id=correlation_id, api_job_id=api_job_id,
            user_id=user_id, pinned=deps.pinned,
            usage_source_prefix=deps.usage_source_prefix, still_ours=deps.still_ours,
        )
        results = await extract_fields(
            ctx=ctx, fields=fields, client=deps.client, forced=forced - already,
            run_id=run_id,
        ) if fields else []
        deps.still_ours()
        outcomes: dict[str, tuple[str, str | None]] = {}
        items: list[dict[str, object]] = []
        counts: dict[str, int] = {}
        for r in results:
            # A read this very run stored (a lost delivery) is its own work.
            reused = r.action == "reuse" and r.read.run_id != run_id
            outcome = "reused" if reused else r.read.status
            outcomes[r.field_id] = (outcome, r.read.id)
            items.append({"run_id": run_id, "doc_id": doc_id, "field_id": r.field_id,
                          "action": r.action if outcome == "reused" else "extract",
                          "reason": r.reason, "outcome": "pending", "read_id": None})
            counts[outcome] = counts.get(outcome, 0) + 1
        for fid in derived_ids:
            items.append({"run_id": run_id, "doc_id": doc_id, "field_id": fid,
                          "action": "derive", "reason": "derived", "outcome": "derived",
                          "read_id": None})
            counts["derived"] = counts.get("derived", 0) + 1
        await repo.add_items(items)
        await repo.set_item_outcomes(run_id, doc_id, outcomes)
        await s.commit()
    attempted = [o for o, _ in outcomes.values() if o != "reused"]
    failed = counts.get("failed", 0)
    if failed and failed == len(attempted) and not counts.get("reused"):
        return "failed", counts, f"{failed} Field(s) could not be read"
    if failed:
        return "partial", counts, f"{failed} Field(s) could not be read"
    return "succeeded", counts, None


# --------------------------------------------------------------------------
# The `extraction` API job (S3; R3.2: registered with the generic job runner).
# --------------------------------------------------------------------------

# The job runner's logger: this handler's lines read as they did when it
# lived in the runner.
_job_log = structlog.get_logger("fdi.modules.jobs.service")


class ExtractionJobServices(Protocol):
    """The slice of a job's services an `extraction` job reads."""

    @property
    def session_factory(self) -> async_sessionmaker[AsyncSession]: ...
    @property
    def store(self) -> ArtifactStore: ...
    @property
    def embedder(self) -> EmbeddingClient | None: ...
    @property
    def vector_store(self) -> VectorStore | None: ...
    @property
    def extractor_client(self) -> ExtractorClient | None: ...
    # Registry R2: an Extraction run pins its prompt and model versions from
    # it at start; None reads with the in-code prompts and the client's model.
    @property
    def llm_registry(self) -> LlmRegistry | None: ...


async def _extraction(params: dict[str, object], services: ExtractionJobServices,
                      ref: JobRef) -> object:
    """An Extraction run (S3): `params` carries only its id -- what to read
    is on the run row, recorded when it was accepted."""
    run_id = str(params["run_id"])
    if services.extractor_client is None:
        error = "extraction is not configured: missing extractor_client"
        async with services.session_factory() as s:
            await ExtractionRepository(s).set_run_status(
                run_id, status="failed", error=error, finished=True
            )
            await s.commit()
        raise JobRejected(error)
    try:
        return await execute_run(
            run_id, session_factory=services.session_factory,
            deps=EngineDeps(
                store=services.store, embedder=services.embedder,
                vector_store=services.vector_store, client=services.extractor_client,
                registry=services.llm_registry,
                still_ours=ref.check_lease,
            ),
            api_job_id=ref.job_id, correlation_id=ref.correlation_id,
        )
    except RunNotFound as exc:
        raise JobRejected(str(exc)) from exc
    except LeaseLost:
        raise  # the worker that has the job now also ends its run
    except Exception as exc:
        # The job is about to be marked failed (terminal), so no redelivery
        # will ever finish this run: fail it too, so it can be retried.
        try:
            async with services.session_factory() as s:
                await ExtractionRepository(s).set_run_status(
                    run_id, status="failed", error=f"{type(exc).__name__}: {exc}",
                    finished=True,
                )
                await s.commit()
        except Exception as record_exc:  # noqa: BLE001 -- must not mask the cause
            _job_log.error("extraction_run.mark_failed_failed", run_id=run_id,
                           error=repr(record_exc))
        raise


RETIRED_JOBS = {"extract": "POST /extract/document", "factsheet": "POST /factsheet/document"}
"""Job kinds whose route was retired (#62), and that route. Nothing submits one
any more, but the kinds stay in the vocabulary: old jobs still list and open."""


async def _retired(params: dict[str, object], services: object, ref: JobRef) -> object:
    """A job queued before its route was retired, or redelivered after: refused,
    so it ends `failed` with a readable error instead of running or retrying."""
    raise JobRejected(
        "this kind of job was retired with its route "
        f"({' and '.join(RETIRED_JOBS.values())}); use POST /api/v1/extractions instead"
    )


def register_job_handlers(registry: JobHandlerRegistry) -> None:
    registry.register("extraction", _extraction)
    for kind in RETIRED_JOBS:
        registry.register(kind, _retired)
