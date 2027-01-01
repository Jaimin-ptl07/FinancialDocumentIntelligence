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
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from contextvars import ContextVar
from pathlib import Path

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
from fdi.modules.companies import ISSUER_STAGE, resolve_and_commit
from fdi.modules.documents import (
    REGISTRY,
    DagResolver,
    RegistryRepository,
    StageStatus,
    StepDispatcher,
)
from fdi.modules.documents.pipeline.step import run_step
from fdi.modules.documents.repositories.steps import StepRepository
from fdi.modules.documents.services.dispatching import StepSender, end_unstarted_step
from fdi.modules.evaluation import CANDIDATES, EvalServices
from fdi.modules.extraction.services.schema_store import load_schema
from fdi.modules.facts import FogReasonStage, project_document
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
    engine = make_engine(db_url or get_settings().database_url)
    try:
        async with make_session_factory(engine)() as s:
            await end_unstarted_step(s, DagResolver(REGISTRY.all()), step_id, repr(error))
            await s.commit()
    except Exception as exc:  # noqa: BLE001 -- Postgres is away too: it is sent again
        log.warning("step.not_recorded", step_id=step_id, error=repr(exc))
    finally:
        await engine.dispose()


async def _deliver_step(step_id: str, rt: TaskRuntime, resolver: DagResolver) -> None:
    async with rt.session_factory() as s:
        step = await StepRepository(s).get_step(step_id)
    status = step.status if step is not None else None
    if step is None or not (
            status == StageStatus.QUEUED
            or status == StageStatus.DONE and step.stage_name in FOLLOWED_UP):
        # A second message for it, or its Report was deleted. A step found `running` is
        # not touched: if its worker was lost the sweep queues the next attempt.
        log.info("step.not_queued", step_id=step_id, status=status)
        return
    doc_id, stage = step.doc_id, step.stage_name
    services = await _step_services(rt, doc_id, stage)
    if status == StageStatus.QUEUED:
        await run_step(
            step_id, session_factory=rt.session_factory, store=rt.store, registry=REGISTRY,
            resolver=resolver, services=services, database_url=rt.database_url,
            lease_seconds=rt.settings.step_lease_seconds,
            azure_model=rt.settings.azure_di_model,
            running_limit=rt.settings.step_limit_total,
        )
        async with rt.session_factory() as s:
            ended = await StepRepository(s).get_step(step_id)
        status = ended.status if ended is not None else None
    if status == StageStatus.DONE:
        await _after_step(stage, doc_id, rt, services, resolver)


async def _step_services(rt: TaskRuntime, doc_id: str, stage: str) -> dict[str, object]:
    services = rt.clients.stage_services()
    # Registry R2: the model-calling stages pin their versions from it
    # (`body_services`); it reads through THIS task's sessions.
    _TASK_SESSIONS.set(rt.session_factory)  # this loop's context only
    services["llm_registry"] = llm_registry(rt.settings)
    # Unlike the clients, this is I/O (a store read, maybe a file read)
    # rather than inert construction, and it runs on EVERY stage for EVERY
    # document -- including OCR, which has nothing to do with FOG mapping. A
    # bad seed file or an unreachable bucket must degrade to "no schema
    # key" (fog_mapping/fog_reason then map nothing and record that
    # honestly in their own diagnostics), never take the whole DAG down.
    try:
        schema, _schema_source = await load_schema(
            store=rt.store, seed_path=rt.settings.extraction_schema_path
        )
        services["schema"] = schema
    except Exception as exc:  # noqa: BLE001 -- degrade, don't fail the DAG
        log.warning("fog.schema_load_failed", doc_id=doc_id, stage=stage, error=repr(exc))
    return services


async def _after_step(
    stage: str, doc_id: str, rt: TaskRuntime, services: Mapping[str, object],
    resolver: DagResolver,
) -> None:
    """What the registry and the facts take from a finished step. Not recorded with it
    (until Task 6, #217): a worker killed between the two has its message delivered
    again, which then does only this. Safe to repeat: both read what is current."""
    if stage == ISSUER_STAGE:
        # Stages have no Postgres access, so filing the Report under its
        # Company happens here, once the issuer artifact exists. A failure
        # leaves the Report unfiled (the backfill re-resolves it), never
        # fails a stage that itself succeeded.
        try:
            link = await resolve_and_commit(
                session_factory=rt.session_factory, store=rt.store, doc_id=doc_id
            )
            log.info(
                "company.report_resolved",
                doc_id=doc_id, company_id=link.company_id, reason=link.reason,
            )
        except Exception as exc:  # noqa: BLE001 -- degrade, don't fail the stage
            log.warning("company.resolve_failed", doc_id=doc_id, error=repr(exc))
    if stage in FACT_PROJECTION_TRIGGERS:
        # The Financial fact projection (S5) needs BOTH the reasoning
        # artifact and the Report's Company and Fiscal year, which arrive
        # from two different stages in either order; whichever completes
        # second projects, the other records why it could not yet. Same
        # posture as filing: a failure never fails the stage.
        await _project_facts(rt.session_factory, rt.store, doc_id, services, chain=resolver)


# The stages whose completion can make a Report's facts projectable.
FACT_PROJECTION_TRIGGERS = frozenset({ISSUER_STAGE, FogReasonStage.name})
# The stages `_after_step` does something for.
FOLLOWED_UP = FACT_PROJECTION_TRIGGERS | {ISSUER_STAGE}


async def _project_facts(
    session_factory: async_sessionmaker[AsyncSession],
    store: ArtifactStore,
    doc_id: str,
    services: Mapping[str, object],
    *,
    force: bool = False,
    chain: DagResolver | None = None,
) -> None:
    """`chain`: called from the stage DAG, where a reasoning artifact that is
    being rebuilt is left alone (#175). The stored facts stand until its own
    completion projects; reading now would mix old and new FOG artifacts."""
    schema = services.get("schema")
    try:
        if chain is not None:
            async with session_factory() as s:
                history = await RegistryRepository(s).completed_history(doc_id)
            reasoning = FogReasonStage.name
            if history.get(reasoning) and reasoning in chain.unsettled(history):
                log.info("facts.waiting_on_reasoning", doc_id=doc_id)
                return
        outcome = await project_document(
            session_factory=session_factory, store=store, doc_id=doc_id,
            formulas_schema=schema if isinstance(schema, Mapping) else {},
            standard_schema_path=get_settings().standard_schema_path, force=force,
        )
        log.info("facts.project_done", doc_id=doc_id, status=outcome.status,
                 reason=outcome.reason, observations=outcome.observations)
    except Exception as exc:  # noqa: BLE001 -- degrade, don't fail the stage
        log.warning("facts.project_failed", doc_id=doc_id, error=repr(exc))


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
# The message of a killed worker is delivered again. If the step was at work that does
# nothing: `sweep_lost_steps` counts the attempt and queues the next, so a step that kills
# its worker does not go round. If it had finished, its follow-up is made up for.
@app.task(name="fdi.run_step", bind=False, ignore_result=True,  # type: ignore[untyped-decorator]
          reject_on_worker_lost=True)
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
    """Re-project one Report's Financial facts outside the stage DAG -- after
    an Invitee re-files it under another Company or corrects its Fiscal year
    (S2.3), or for a backfill."""
    async with task_runtime(ensure_bucket=False) as rt:
        services: dict[str, object] = {}
        try:
            schema, _ = await load_schema(store=rt.store,
                                          seed_path=rt.settings.extraction_schema_path)
            services["schema"] = schema
        except Exception as exc:  # noqa: BLE001 -- project without composed sums
            log.warning("facts.schema_load_failed", doc_id=doc_id, error=repr(exc))
        await _project_facts(rt.session_factory, rt.store, doc_id, services, force=force)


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
    "AGENT_QUEUE", "ALL_PROMPTS", "FACT_PROJECTION_TRIGGERS", "project_facts_task",
    "run_agent_task", "run_job_task", "run_stage_task", "run_step_task",
]
