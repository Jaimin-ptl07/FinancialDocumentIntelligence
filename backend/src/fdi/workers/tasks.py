"""Tasks. THE canonical shape for every stage in SP-2..SP-18.

Five rules, each closing a verified failure:

1. The task is `def`, never `async def`. Celery has no native async support;
   `async def` returns an un-awaited coroutine and reports SUCCESS. Measured on
   Celery 5.6.3: `@app.task` accepts an `async def` WITHOUT complaint and calling
   it hands back `<coroutine object>`. Guarded by tests/unit/test_no_async_celery_tasks.py.
2. The correlation ID is bound in the SYNC wrapper, BEFORE asyncio.run().
   contextvars is copy-in / no-copy-out: bind it inside the loop and the caller
   never sees it.
3. The bind is UNCONDITIONAL and the clear is in a `finally`. Prefork reuses one
   process for up to `worker_max_tasks_per_child` (50) tasks and Celery resets
   NOTHING between them -- `celery/app/trace.py`, `celery/concurrency/prefork.py`
   and `billiard/pool.py` contain no reference to contextvars at all. A wrapper
   that binds only `if correlation_id` therefore lets a job dispatched without one
   inherit the PREVIOUS job's ID and log under it. Measured through Celery's own
   tracer: job A bound 'cid-A', job B ran with no ID and its body read 'cid-A'.
   Minting when absent keeps every line attributable; clearing keeps this task's
   ID from becoming the next one's default.
4. The engine is created INSIDE the coroutine and disposed in `finally`. A pool
   built at import is inherited across fork() and corrupts silently.
5. The failure handler NEVER masks the cause. `mark_failed` can raise (the job id
   may not exist; the DB may be the thing that broke), and an exception escaping
   an `except` block REPLACES the one being handled. Celery then records the
   bookkeeping failure as the task's error -- and with `result_serializer="json"`
   the original is gone for good: `__context__` is not serialised, so a client's
   `result.get()` re-raises only the mask. Bookkeeping is best-effort; the
   diagnosis is not.

Config is read LAZILY (on the right-hand side of each `or`), so a caller that
injects every dependency reads no Settings at all. Note this is the only place
that is true: `fdi.workers.app` builds Settings at import to construct the Celery
app, so a worker with broken config still fails at import, not here.
"""

import asyncio
from collections.abc import AsyncIterator, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Final

import structlog
from langgraph.checkpoint.base import BaseCheckpointSaver
from minio import Minio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from fdi.core.config import Settings, get_settings
from fdi.core.logging import (
    bind_correlation_id,
    clear_correlation_id,
    new_correlation_id,
)
from fdi.infrastructure.db.engine import make_engine, make_session_factory
from fdi.infrastructure.storage.artifact_store import ArtifactStore
from fdi.modules.agents.infrastructure.checkpointer import (
    checkpoints_ready,
    open_checkpointer,
    run_coroutine,
)
from fdi.modules.agents.infrastructure.langfuse_api import score_sink
from fdi.modules.agents.ports import AgentClient
from fdi.modules.agents.runtime.runs import AgentRunService
from fdi.modules.agents.runtime.specs import RunRejected, RuntimeDeps
from fdi.modules.documents import (
    REGISTRY,
    DagResolver,
    DispatchLimits,
    RetryRules,
    StageStatus,
    StepDispatcher,
    StepFailure,
)
from fdi.modules.documents.pipeline.breakers import says_away
from fdi.modules.documents.pipeline.failures import Failure, FailureKind, classify
from fdi.modules.documents.pipeline.step import run_step
from fdi.modules.documents.repositories.steps import StepRepository
from fdi.modules.documents.services.dispatching import StepSender, postpone_step
from fdi.modules.documents.services.ocr_operations import OcrSettings
from fdi.modules.documents.services.paid_calls import PaidCallSettings
from fdi.modules.evaluation import CANDIDATES, EvalServices
from fdi.modules.extraction.services.schema_store import load_schema
from fdi.modules.facts import project_document
from fdi.modules.jobs import OutboxPublisher, execute_job, publish_pending
from fdi.modules.llmops import (
    LlmRegistry,
    fallback_versions,
    resolve_code_revision,
)
from fdi.modules.research.graphs import budget_from_settings, default_graphs
from fdi.modules.research.supervisor.state import SUPERVISOR_GRAPH
from fdi.modules.usage import SpendCap, UsagePrices
from fdi.observability.langfuse import LangfuseConfig
from fdi.workers.app import AGENT_QUEUE, app
from fdi.workers.composition import ALL_PROMPTS, JobServices, TaskRuntime, task_runtime

log = structlog.get_logger(__name__)


_NEED_THE_TAXONOMY: Final = frozenset({"fog_mapping", "fog_reason", "facts"})


async def _run_step_async(
    step_id: str,
    *,
    db_url: str | None = None,
    client: Minio | None = None,
    store_bucket: str | None = None,
    sender: StepSender | None = None,
) -> None:
    """One delivery of one step, on one event loop. Keyword args let tests inject
    containers and a broker; production passes none and reads Settings."""
    try:
        async with task_runtime(db_url=db_url, client=client, store_bucket=store_bucket) as rt:
            resolver = DagResolver(REGISTRY.all())
            dispatcher = StepDispatcher.from_settings(
                rt.session_factory, sender or run_step_task, rt.settings,
                database_url=rt.database_url)
            try:
                await _deliver_step(step_id, rt, resolver)
            finally:
                # However this ended, a place may be free now, and steps may be due.
                await dispatcher.flush(wait=True)
    except Exception as exc:
        await _record_unstarted(step_id, exc, db_url)
        raise


async def _record_unstarted(step_id: str, error: Exception, db_url: str | None) -> None:
    """If the step is still queued, this delivery failed before it could start it: MinIO
    is down, say. On an engine of its own, as the failure may be the runtime's."""
    settings = get_settings()
    engine = make_engine(db_url or settings.database_url)
    try:
        async with make_session_factory(engine)() as s:
            await postpone_step(s, step_id, repr(error), cause=error,
                                breakers=RetryRules.from_settings(settings).breakers)
            await s.commit()
    except Exception as exc:  # noqa: BLE001 -- Postgres is away too: it is sent again
        log.warning("step.not_recorded", step_id=step_id, error=repr(exc))
    finally:
        await engine.dispose()


async def _deliver_step(step_id: str, rt: TaskRuntime, resolver: DagResolver) -> None:
    async with rt.session_factory() as s:
        step = await StepRepository(s).get_step(step_id)
    if step is None or step.status != StageStatus.QUEUED:
        # A second message for it, or its Report was deleted. A step found `running` is
        # not touched: if its worker was lost the sweep queues the next attempt.
        log.info("step.not_queued", step_id=step_id, status=step.status if step else None)
        return
    services = await _step_services(rt, step.doc_id, step.stage_name)
    await run_step(
        step_id, session_factory=rt.session_factory, store=rt.store, registry=REGISTRY,
        resolver=resolver, services=services, database_url=rt.database_url,
        lease_seconds=rt.settings.step_lease_seconds, azure_model=rt.settings.azure_di_model,
        lanes=DispatchLimits.from_settings(rt.settings).lanes,
        rules=RetryRules.from_settings(rt.settings),
        paid_settings=PaidCallSettings.from_settings(rt.settings),
        ocr_settings=OcrSettings.from_settings(rt.settings),
    )


async def _step_services(rt: TaskRuntime, doc_id: str, stage: str) -> dict[str, object]:
    services = rt.clients.stage_services()
    # Registry R2: the model-calling stages pin their versions from it
    # (`body_services`); it reads through THIS task's sessions.
    _TASK_SESSIONS.set(rt.session_factory)  # this loop's context only
    services["llm_registry"] = llm_registry(rt.settings)
    services["standard_schema_path"] = rt.settings.standard_schema_path  # the Concepts
    # Read for every step, and not one of them should fail for want of what it does not use.
    # Those that use it do not begin while the store is away: they are sent again later, and
    # no attempt is used. Nothing else is waited for, as nothing would end that: the step
    # begins without it, and fails with the reason (`needed_taxonomy`).
    try:
        schema, _schema_source = await load_schema(
            store=rt.store, seed_path=rt.settings.extraction_schema_path
        )
        services["schema"] = schema
    except Exception as exc:
        if stage in _NEED_THE_TAXONOMY:
            failure = classify(exc, stage)
            if says_away(failure, stage):
                raise
            services["schema_failure"] = _without_the_taxonomy(failure)
        log.warning("fog.schema_load_failed", doc_id=doc_id, stage=stage, error=repr(exc))
    return services


def _without_the_taxonomy(failure: Failure) -> StepFailure:
    """A refusal stops the step at once. The rest may pass, and is tried a few times. It is
    never `missing_input`: that has the steps before this one make their results again."""
    message = f"the taxonomy document could not be read: {failure.detail}"
    if failure.kind is FailureKind.REFUSED:
        return StepFailure(FailureKind.REFUSED, message, service=failure.service)
    return StepFailure(FailureKind.UNAVAILABLE, message)


# `type: ignore[untyped-decorator]` is NOT optional here, and every stage in
# SP-2..SP-18 will need it. Celery 5.6.3 ships no `py.typed` and no stubs are
# installed, so with `ignore_missing_imports = true` the whole package resolves to
# Any -- which makes `app.task(...)` an UNTYPED decorator, and `--strict` implies
# `disallow_untyped_decorators`. Without this, `mypy --strict src` fails:
#
#   error: Untyped decorator makes function "run_step_task" untyped  [untyped-decorator]
#
# Scoped to this line on purpose: a module-wide `disallow_untyped_decorators =
# false` override would also wave through a genuinely untyped decorator added
# later. `--strict` also implies `warn_unused_ignores`, so if `celery-types` is
# ever added this comment fails the gate rather than rotting silently.
#
# Unlike the other tasks' (`fdi.workers.app`), the message of a killed process is not
# delivered again. Postgres is the queue, and knows the step either way: one at work is
# ended by `sweep_lost_steps`, which counts the attempt, and one not claimed yet is sent
# again by the relay after `FDI_STEP_RESEND_AFTER_SECONDS`. Delivered again at once, a
# message whose process dies before its claim, which counts no attempt, would go round and
# kill one process after another.
@app.task(name="fdi.run_step", bind=False, ignore_result=True,  # type: ignore[untyped-decorator]
          reject_on_worker_lost=False)
def run_step_task(step_id: str, correlation_id: str = "") -> None:
    """Sync wrapper. Binds correlation BEFORE asyncio.run, clears in finally
    (unconditional bind -- a prefork process reuses across jobs). Its time limit comes
    with the message, by stage."""
    bind_correlation_id(correlation_id or new_correlation_id())
    try:
        asyncio.run(_run_step_async(step_id))
    finally:
        clear_correlation_id()


async def _request_stage_async(
    doc_id: str, stage_name: str, correlation_id: str, *, db_url: str | None = None,
    sender: StepSender | None = None,
) -> None:
    async with task_runtime(db_url=db_url, ensure_bucket=False) as rt:
        dispatcher = StepDispatcher.from_settings(
            rt.session_factory, sender or run_step_task, rt.settings,
            database_url=rt.database_url)
        try:
            known = await dispatcher.request(doc_id=doc_id, from_stage=stage_name,
                                             correlation_id=correlation_id)
        except ValueError:  # the stage is gone
            known = False
        if not known:
            log.warning("step.legacy_message_dropped", doc_id=doc_id, stage=stage_name)
            return
        await dispatcher.flush(wait=True)


@app.task(name="fdi.run_stage", bind=False,  # type: ignore[untyped-decorator]
          autoretry_for=(Exception,), retry_backoff=5, retry_backoff_max=300, max_retries=12)
def run_stage_task(doc_id: str, stage_name: str, correlation_id: str = "") -> None:
    """For messages sent before steps were kept in Postgres (#216): each becomes a
    request. Nothing else holds what it asks for, so it is tried again while Postgres is
    away. Nothing publishes this any more; it goes in the next release."""
    corr = correlation_id or new_correlation_id()
    bind_correlation_id(corr)
    try:
        asyncio.run(_request_stage_async(doc_id, stage_name, corr))
    finally:
        clear_correlation_id()


async def _project_facts_async(doc_id: str, *, force: bool = False) -> None:
    """Project one Report's Financial facts again, outside its Processing runs. A
    failure is only logged; the `facts` step is what a Report's own facts come from."""
    async with task_runtime(ensure_bucket=False) as rt:
        try:
            schema, _ = await load_schema(store=rt.store,
                                          seed_path=rt.settings.extraction_schema_path)
            outcome = await project_document(
                session_factory=rt.session_factory, store=rt.store, doc_id=doc_id,
                formulas_schema=schema,
                standard_schema_path=rt.settings.standard_schema_path, force=force)
        except Exception as exc:  # noqa: BLE001 -- see above
            log.warning("facts.project_failed", doc_id=doc_id, error=repr(exc))
            return
        log.info("facts.project_done", doc_id=doc_id, status=outcome.status,
                 reason=outcome.reason, observations=outcome.observations)


@app.task(name="fdi.project_facts", bind=False)  # type: ignore[untyped-decorator]
def project_facts_task(doc_id: str, correlation_id: str = "", force: bool = False) -> None:
    corr = correlation_id or new_correlation_id()
    bind_correlation_id(corr)
    try:
        asyncio.run(_project_facts_async(doc_id, force=force))
    finally:
        clear_correlation_id()


async def _run_job_async(job_id: str, *, db_url: str | None = None) -> None:
    """One API job (T5) on one event loop -- rule 4: the engine lives and dies
    inside it. Clients are built exactly as the API builds them in lifespan,
    so a job sees the same configuration its route validated against."""
    async with task_runtime(db_url=db_url) as rt:
        c = rt.clients
        _TASK_SESSIONS.set(rt.session_factory)  # this loop's context only
        services = JobServices(
            session_factory=rt.session_factory,
            store=rt.store,
            embedder=c.embedder,
            vector_store=c.vector_store,
            agent_client=c.agent,
            extractor_client=c.extractor,
            candidates=CANDIDATES,
            lease_seconds=rt.settings.agent_lease_seconds,
            # Registry R2: an Extraction run pins its versions at start.
            llm_registry=llm_registry(rt.settings),
            llm_eval=_eval_services(rt.settings, rt.session_factory, rt.store, c.extractor,
                                    c.agent),
        )
        await execute_job(job_id, services)


def _eval_services(settings: Settings, session_factory: "async_sessionmaker[AsyncSession]",
                   store: ArtifactStore, extractor: object | None,
                   agent: AgentClient | None) -> EvalServices:
    """Registry R4: an `llm_eval` job's services. Its child Agent runs are
    published at once on the outbox fast path (the relay would also publish
    them). It waits for each S1 item at most twice the agent's wall clock
    plus 5 minutes of queueing, and for the whole eval at most
    `EVAL_DEADLINE_SECONDS`.

    Queue routing (carried, R4 final review I2): an `llm_eval` job runs on
    the default job queue like every API job and holds that worker slot for
    the whole eval, while its two child runs at a time hold agent slots.
    `start_eval` lets one eval run at a time; a dedicated queue is later
    work."""

    async def publish(outbox_ids: Sequence[str]) -> None:
        await publish_pending(session_factory, OutboxPublisher(
            agent_run=run_agent_task, api_job=run_job_task), ids=outbox_ids)

    return EvalServices(
        session_factory=session_factory, store=store, registry=llm_registry(settings),
        benchmark_dir=Path(settings.benchmark_dir),
        supervisor=default_graphs(
            ask_max_tool_calls=settings.agent_ask_max_tool_calls)[SUPERVISOR_GRAPH],
        base_budget=budget_from_settings(settings), spend_cap=SpendCap.from_settings(settings),
        publish=publish, extractor=extractor,
        judge_client=agent,
        schema=None, extraction_schema_path=settings.extraction_schema_path,
        prices=UsagePrices.from_settings(settings), usd_to_inr=settings.usd_to_inr_rate,
        code_revision=resolve_code_revision(None, settings),
        child_timeout_seconds=2.0 * settings.agent_wall_clock_seconds + 300.0,
    )


# Same `type: ignore` as run_step_task, same reason (Celery is untyped).
@app.task(name="fdi.run_job", bind=False)  # type: ignore[untyped-decorator]
def run_job_task(job_id: str, correlation_id: str = "") -> None:
    """Sync wrapper for an API job: rules 1-3 exactly as run_step_task -- bind
    the submitting request's correlation id before asyncio.run, unconditionally,
    and clear it in finally, so the job's log lines carry the id the caller
    got in its 202."""
    bind_correlation_id(correlation_id or new_correlation_id())
    try:
        asyncio.run(_run_job_async(job_id))
    finally:
        clear_correlation_id()


# --------------------------------------------------------------------------
# Registry R2 (#118): ONE prompt and model registry resolver per worker
# process. Built lazily (unit tests import this module without Settings),
# polling only (`listen_dsn=None`): every task runs on its own short
# `asyncio.run` loop, so a LISTEN connection could never outlive one. Its cache
# does NOT save a read per task: a new loop invalidates it (`_bind_loop`), so
# each task's first pin reads the registry afresh, and what survives between
# tasks is only the degraded data an outage may serve. Rule 4 still holds --
# the resolver holds no engine; it reads through the session factory of the
# task that is running, which EVERY task that may pin binds in
# `_TASK_SESSIONS` (stage, job and agent tasks): an unbound pin would count as
# an outage and serve degraded versions to later, correctly bound tasks.
# --------------------------------------------------------------------------

_TASK_SESSIONS: ContextVar["async_sessionmaker[AsyncSession] | None"] = ContextVar(
    "fdi_registry_task_sessions", default=None)
_LLM_REGISTRY: LlmRegistry | None = None


def _task_session() -> AbstractAsyncContextManager[AsyncSession]:
    factory = _TASK_SESSIONS.get()
    if factory is None:  # the resolver falls back to code, never a draft
        raise RuntimeError("no task session factory is bound for the LLM registry")
    return factory()


def llm_registry(settings: Settings) -> LlmRegistry:
    """This process's registry resolver, built on first use."""
    global _LLM_REGISTRY
    if _LLM_REGISTRY is None:
        _LLM_REGISTRY = LlmRegistry(_task_session,
                                    fallback=fallback_versions(settings, ALL_PROMPTS),
                                    listen_dsn=None)
    return _LLM_REGISTRY


# --------------------------------------------------------------------------
# S6: Agent runs, on their own queue and worker pool (`fdi.agent`, design
# §15) so a long investigation never takes a slot ingestion needs.
# --------------------------------------------------------------------------


async def _run_agent_async(run_id: str, dispatch_version: int, *, db_url: str | None = None
                           ) -> str:
    """One delivery of one Agent run, on one event loop (rule 4: the engine
    and the checkpointer's connection live and die inside it)."""
    async with task_runtime(db_url=db_url) as rt:
        ready: list[bool] = []

        @asynccontextmanager
        async def checkpointer() -> AsyncIterator[BaseCheckpointSaver]:  # type: ignore[type-arg]
            if not ready:
                if not await checkpoints_ready(rt.database_url):
                    raise RunRejected(
                        "the checkpoint tables do not exist: run `fdi-agent setup-checkpoints` "
                        "(a deploy step beside `alembic upgrade head`), then resume this run"
                    )
                ready.append(True)
            async with open_checkpointer(rt.database_url) as saver:
                yield saver

        c = rt.clients
        _TASK_SESSIONS.set(rt.session_factory)  # this loop's context only
        deps = RuntimeDeps(
            session_factory=rt.session_factory, store=rt.store, checkpointer=checkpointer,
            agent_client=c.agent, prompts=ALL_PROMPTS, embedder=c.embedder,
            vector_store=c.vector_store,
            lease_seconds=rt.settings.agent_lease_seconds,
            graphs=default_graphs(ask_max_tool_calls=rt.settings.agent_ask_max_tool_calls),
            extractor=c.extractor,
            extraction_approval_cells=rt.settings.agent_extraction_approval_cells,
            # O5 (#106): run-quality scores onto the run's Langfuse trace.
            score_sink=score_sink(LangfuseConfig.from_settings(rt.settings)),
            registry=llm_registry(rt.settings),
        )
        return await AgentRunService(deps).execute(run_id, dispatch_version)


# Routed to AGENT_QUEUE and time-limited by fdi.workers.app's config, not
# here: the decorator runs at import, and the routing must be visible to the
# publisher (the API, the relay) as well as to the worker.
@app.task(name="fdi.run_agent", bind=False)  # type: ignore[untyped-decorator]
def run_agent_task(run_id: str, dispatch_version: int, correlation_id: str = "") -> str:
    """Sync wrapper (rules 1-3, as run_step_task). Idempotent per delivery:
    a duplicate or superseded message returns why it did nothing."""
    bind_correlation_id(correlation_id or new_correlation_id())
    try:
        return run_coroutine(_run_agent_async(run_id, int(dispatch_version)))
    finally:
        clear_correlation_id()


__all__ = [
    "AGENT_QUEUE", "ALL_PROMPTS", "project_facts_task", "run_agent_task",
    "run_job_task", "run_stage_task", "run_step_task",
]
