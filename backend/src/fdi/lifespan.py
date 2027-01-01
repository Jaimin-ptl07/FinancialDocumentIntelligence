"""The API process's lifespan: engine, clients and registries startup + shutdown.

Kept apart from the app factory (`fdi.main`). It is the API's composition
root: the one place that builds the concrete clients and hands them to routes
through `app.state`, and the one place the API process may name `fdi.workers`
(see the local import below).
"""

import asyncio
import contextlib
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from zoneinfo import ZoneInfo

import structlog
from fastapi import FastAPI

from fdi.core.config import get_settings
from fdi.core.logging import configure_logging
from fdi.infrastructure.db.engine import make_engine, make_session_factory
from fdi.infrastructure.embeddings.bge import BgeEmbeddingClient
from fdi.infrastructure.storage.artifact_store import (
    ArtifactStore,
    build_presign_client,
    build_store_client,
)
from fdi.infrastructure.storage.parsed_cache import process_cache
from fdi.modules.agents.infrastructure.azure_agent import AzureOpenAIAgentClient
from fdi.modules.agents.infrastructure.notify import RunEventNotifier
from fdi.modules.companies.dependencies import BATCH_UPLOADS_AT_ONCE
from fdi.modules.documents import (
    REGISTRY,
    DagResolver,
    ReportStatuses,
    RetryRules,
    StatusSettings,
    StepDispatcher,
)
from fdi.modules.extraction import load_schema
from fdi.modules.extraction.infrastructure.azure_extractor import AzureOpenAIExtractorClient
from fdi.modules.extraction.services.schemas import import_standard_schema_file
from fdi.modules.jobs import RateLimits
from fdi.modules.llmops import LlmRegistry, fallback_versions, raw_dsn
from fdi.modules.llmops.ports import ModelProbe, UsageLedgerFactory
from fdi.modules.research.graphs import budget_from_settings, default_graphs
from fdi.modules.retrieval.infrastructure.milvus import MilvusVectorStore
from fdi.modules.retrieval.infrastructure.postgres_graph import PostgresGraphStore
from fdi.modules.usage import DailyQuota, SpendCap, UsagePrices, UsageRepository

log = structlog.get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Owns the engine. Created here — inside the running loop — not at import."""
    settings = get_settings()
    # FIRST, before anything else in this function can log. An unconfigured
    # structlog renders through rich, which is unencodable on cp1252 stdout, and
    # that UnicodeEncodeError escapes whatever was logging -- the failure mode
    # that made Task 15's 500 handler return a bodyless response. get_settings()
    # above cannot log; it can only raise, and a config error must reach the
    # console however logging is set up.
    configure_logging(settings.log_level)

    engine = make_engine(settings.database_url)
    client = build_store_client(settings)
    # A SECOND client, used ONLY to sign download URLs for the browser's view of
    # the store (see build_presign_client).
    presign_client = build_presign_client(settings)

    app.state.engine = engine
    app.state.session_factory = make_session_factory(engine)
    app.state.minio = client
    app.state.artifact_store = ArtifactStore(
        client, bucket=settings.s3_bucket, presign_client=presign_client,
        cache=process_cache(),
    )
    # Bucket creation was previously lazy -- only /health's s3 probe or a
    # worker's first task happened to call ensure_bucket(). On a fresh
    # environment (bucket never created), any OTHER route hit first raised
    # minio.error.S3Error: NoSuchBucket instead of the app just working.
    # Doing it here means the bucket exists before the app can serve traffic.
    #
    # But an UNREACHABLE object store must not keep the app from BOOTING: the
    # process can come up degraded and let /ready say so -- the same
    # restart-loop reasoning as /health-vs-/ready (a backend outage is not a
    # reason to kill or refuse to start the API). Warning, not exception, and
    # the same suppress-if-logging-itself-breaks idiom as /ready's _probe.
    # When the store IS reachable this changes nothing: the bucket is ensured
    # exactly as before.
    try:
        await app.state.artifact_store.ensure_bucket()
    except Exception as exc:
        with contextlib.suppress(Exception):
            log.warning(
                "startup.bucket_ensure_failed",
                bucket=settings.s3_bucket,
                error=repr(exc),
            )
    app.state.embedder = BgeEmbeddingClient.from_settings(settings)
    app.state.vector_store = MilvusVectorStore.from_settings(settings)
    app.state.graph_store = PostgresGraphStore(app.state.session_factory)
    app.state.entity_threshold = settings.entity_sim_threshold
    agent_client = AzureOpenAIAgentClient.from_settings(settings)
    app.state.agent_client = agent_client
    # R21.1: the usage ledger llmops' test call writes through (a factory
    # taking the request's session; `UsageRepository` satisfies `UsageLedger`).
    usage_ledger: UsageLedgerFactory = UsageRepository  # mypy checks the fit
    app.state.usage_ledger = usage_ledger
    app.state.extractor_client = AzureOpenAIExtractorClient.from_settings(settings)
    app.state.corrections_need_permission = settings.atlas_endpoint is not None
    app.state.extraction_schema_path = settings.extraction_schema_path
    app.state.extraction_run_max_reports = settings.extraction_run_max_reports
    # S3: a fresh database gets the FDI standard Extraction schema (version 1)
    # without a manual step. Only when it has none -- a NEW standard version
    # is the explicit `fdi-schemas import-standard`. Best effort, like the
    # bucket above: an unreachable database or a missing document degrades
    # the schema routes, it does not keep the API from booting.
    try:
        async with app.state.session_factory() as s:
            imported = await import_standard_schema_file(
                s, settings.standard_schema_path, only_if_absent=True
            )
            await s.commit()
        if imported is not None:
            log.info("startup.standard_schema_imported",
                     version=imported.summary.version,
                     fields=imported.summary.field_count)
    except Exception as exc:
        with contextlib.suppress(Exception):
            log.warning("startup.standard_schema_import_failed",
                        path=settings.standard_schema_path, error=repr(exc))

    # THE one place `api` may name `fdi.workers`, and the reason it is legal here
    # is that this function is the composition root: it is where concrete things
    # are chosen and handed to abstractions, and nothing imports it back. Routes
    # take a StepDispatcher; only this line knows which task is inside it.
    #
    # Deliberately a local import, not a module-level one. At module level it
    # would import the Celery app -- which builds Settings in its own module body
    # -- at `import fdi.main` (which imports this module) time, i.e. during test
    # COLLECTION, before any
    # fixture has set the environment.
    #
    # `.importlinter` exempts exactly `fdi.lifespan -> fdi.workers.tasks`. It does
    # NOT make `api -> workers` legal: putting this import in a router
    # breaks the contract again, which was re-run and confirmed rather than
    # inferred from the config syntax.
    #
    # Importing the tasks also imports `fdi.workers.composition`, which
    # imports every module's `stages` package -- what registers the
    # built-in stages into `REGISTRY` for THIS process -- the API never resolves a
    # DAG itself, but the resolver's registry must still be populated for anything
    # downstream that inspects it.
    from fdi.modules.jobs import (
        OutboxDispatcher,
        OutboxPublisher,
    )
    from fdi.workers.tasks import (
        ALL_PROMPTS,
        run_agent_task,
        run_job_task,
        run_step_task,
    )

    # REGISTRY is populated as a side effect of the import above (composition
    # imports every module's stages), so it must be built AFTER
    # that import, not before.
    app.state.resolver = DagResolver(REGISTRY.all())

    # Re-assert the broker from THIS process's Settings, rather than inheriting
    # whatever was in os.environ the first time fdi.workers.app was imported.
    #
    # workers/app.py builds one module-level app, which reads Settings the first
    # time anything in the process reads its conf (#150), so its broker_url is
    # frozen at that first read, forever -- measured: a later os.environ change
    # plus get_settings.cache_clear() does NOT move it. In production that is
    # invisible (env is set before uvicorn starts).
    # Under test it made the suite depend on FILESYSTEM SORT ORDER: it passed only
    # because `tests/integration` collects before `tests/unit`, so the Celery app
    # happened to be built with the container's broker first. Forcing the reverse
    # order hangs -- /ping-job retries against the stub host `h` forever, exit 124.
    #
    # The composition root owns wiring, so it should say which broker it dispatches
    # to instead of depending on import order to be lucky.
    run_step_task.app.conf.broker_url = settings.broker_url
    run_step_task.app.conf.result_backend = settings.result_backend

    # E2 (#216): a request commits its steps, then this sends what is due; the relay
    # sends what this could not.
    app.state.dispatcher = StepDispatcher.from_settings(
        app.state.session_factory, run_step_task, settings)
    app.state.batch_uploads = asyncio.Semaphore(BATCH_UPLOADS_AT_ONCE)
    # T5/S6: the expensive routes queue API jobs and Agent runs through the
    # transactional outbox (ADR-0010) -- the row commits with the request,
    # then this publishes it; the relay (`fdi-agent relay`) publishes what
    # this could not. Same Celery app as the step task, so the broker
    # re-assertion above covers both tasks too.
    app.state.job_dispatcher = OutboxDispatcher(
        app.state.session_factory,
        OutboxPublisher(agent_run=run_agent_task, api_job=run_job_task),
    )
    # S6: configuration's Agent run budget and the graphs a run can be.
    app.state.agent_budget = budget_from_settings(settings)
    app.state.agent_graphs = default_graphs(
        ask_max_tool_calls=settings.agent_ask_max_tool_calls
    )
    # S6: wakes Run event streams on Postgres NOTIFY; streams poll without it.
    app.state.run_event_notifier = RunEventNotifier(settings.database_url)
    app.state.run_event_notifier.start()
    # Registry R5 (#121, spec sec 5.2): ONE resolver for the process, on this
    # long-lived loop, so it LISTENs -- an approval's NOTIFY reaches it at
    # once. Routes that plan or judge extraction reads pin from it.
    app.state.llm_registry = LlmRegistry(
        app.state.session_factory, fallback=fallback_versions(settings, ALL_PROMPTS),
        listen_dsn=raw_dsn(settings.database_url))
    app.state.llm_registry.start_listening()

    async def step_keys() -> Mapping[str, object]:
        """What the worker gives `key_material` (`fdi.workers.tasks`)."""
        schema, _ = await load_schema(
            store=app.state.artifact_store, seed_path=settings.extraction_schema_path)
        return {"schema": schema, "llm_pinned": await app.state.llm_registry.pin()}

    # #224: what happened to a Report, and what a Retry would cost.
    app.state.report_statuses = ReportStatuses(
        REGISTRY, app.state.resolver, app.state.artifact_store,
        StatusSettings(
            prices=UsagePrices.from_settings(settings), usd_to_inr=settings.usd_to_inr_rate,
            page_price_inr=settings.ocr_cost_per_page_inr,
            rules=RetryRules.from_settings(settings),
            time_zone=ZoneInfo(settings.display_time_zone)),
        step_keys)

    # `CANDIDATES` is filled at boot (R3.2): importing `fdi.workers.tasks`
    # above imports the worker's composition root, `fdi.workers.composition`,
    # which registers the built-in eval candidates (`UppercaseCandidate`)
    # along with every job kind's handler and every outbox sweeper. Without
    # that import the registry stays empty in this process and every `/eval`
    # call 404s with "candidate not found", even for `"uppercase"`. It is
    # done here, not at module level, so that importing `fdi.main` for its
    # FastAPI type alone does not have the side effect of registering them.
    from fdi.modules.evaluation import CANDIDATES

    app.state.candidates = CANDIDATES

    # T7: per-Invitee limits. The quota has its own connection pool: it is
    # charged while the request holds a connection from the main one.
    quota_engine = make_engine(settings.database_url)
    app.state.rate_limits = RateLimits(
        quota=DailyQuota(
            make_session_factory(quota_engine),
            window_seconds=settings.rate_limit_window_seconds,
        ),
        jobs_per_day=settings.rate_limit_jobs_per_day,
        uploads_per_day=settings.rate_limit_uploads_per_day,
        retries_per_day=settings.rate_limit_retries_per_day,
        max_concurrent_jobs=settings.rate_limit_max_concurrent_jobs,
        stale_job_seconds=settings.rate_limit_stale_job_seconds,
        spend=SpendCap.from_settings(settings),
    )
    # R23.1: usage reads the cap, llmops the probe, from their own keys; the composition
    # root is the only place that knows they are the limits' spend and the agent client.
    app.state.spend_cap = app.state.rate_limits.spend
    model_probe: ModelProbe | None = agent_client  # mypy checks the fit
    app.state.model_probe = model_probe
    try:
        yield
    finally:
        try:
            await app.state.run_event_notifier.stop()
        finally:
            # Its own try: a notifier that fails to stop must not leave the
            # registry's LISTEN connection open.
            await app.state.llm_registry.close()
        await quota_engine.dispose()
        await engine.dispose()
