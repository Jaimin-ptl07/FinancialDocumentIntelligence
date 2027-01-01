"""Configuration. Environment only — Compose reads .env and injects it."""

import os
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic_settings.sources import EnvSettingsSource, PydanticBaseSettingsSource

# Repo root, computed from THIS file's own on-disk location
# (backend/src/fdi/core/config.py -> core -> fdi -> src -> backend ->
# repo root), not a bare relative string. A bare "docs/architecture/..."
# default only resolves when cwd happens to BE the repo root, which is
# neither of this project's two real execution contexts: `uv run --directory
# backend` (cwd backend/) or the built Docker image's `WORKDIR /app`. This
# is cwd-independent for local/test execution (the package installs
# editable, so __file__ is this source path); see backend/Dockerfile's COPY
# of the schema file for the deployed-image side of this.
_REPO_ROOT = Path(__file__).resolve().parents[4]

_SCHEMA_RELPATH = Path("docs") / "architecture" / "field-extraction-schema.json"
_STANDARD_SCHEMA_RELPATH = Path("docs") / "architecture" / "field-extraction-schema.v4_3.json"
_BENCHMARK_RELPATH = Path("docs") / "groundtruth" / "benchmark" / "v0"


def _first_existing(*candidates: Path) -> Path:
    """The first candidate that is a real file, else the first candidate.

    Falling back to `candidates[0]` rather than raising keeps Settings
    constructible in a checkout that has not got the file, which the unit
    suite relies on; the caller that actually reads it reports the miss.
    """
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return candidates[0]


def _default_schema_path() -> Path:
    """Where the seed extraction schema lives, in BOTH execution contexts.

    `_REPO_ROOT` is `parents[4]` of this file, which is the repo root only
    for the editable install (`backend/src/fdi/core/config.py`). Inside
    the built image the package is at
    `/app/.venv/lib/python3.13/site-packages/fdi/core/config.py`, so
    `parents[4]` is `/app/.venv/lib` and the default pointed at a file that
    has never existed there.

    That failed silently, which is the damaging part: `load_schema` returns
    `({}, "seed")` for an unreadable seed, so `GET /schema` answered 200 with
    zero modules and document extraction (a route since retired) read nothing
    at all, with no error anywhere. The Dockerfile COPYs the file to `<WORKDIR>/docs/...`,
    so cwd is the candidate that resolves in the image.
    """
    return _first_existing(
        _REPO_ROOT / _SCHEMA_RELPATH,
        Path.cwd() / _SCHEMA_RELPATH,
    )


def _default_standard_schema_path() -> Path:
    """Where the FDI standard Extraction schema document (v4.3, merged)
    lives, resolved exactly like `_default_schema_path` -- repo checkout
    first, the image's WORKDIR copy second (backend/Dockerfile COPYs it)."""
    return _first_existing(
        _REPO_ROOT / _STANDARD_SCHEMA_RELPATH,
        Path.cwd() / _STANDARD_SCHEMA_RELPATH,
    )


def _default_benchmark_dir() -> Path:
    """The S1 benchmark (`docs/groundtruth/benchmark/v0`), resolved like the
    schema files: the repo checkout first, the image's WORKDIR copy second
    (backend/Dockerfile COPYs `docs/groundtruth`). A directory, not a file."""
    for candidate in (_REPO_ROOT / _BENCHMARK_RELPATH, Path.cwd() / _BENCHMARK_RELPATH):
        if candidate.is_dir():
            return candidate
    return _REPO_ROOT / _BENCHMARK_RELPATH


class _EmptyIsUnsetEnvSource(EnvSettingsSource):
    """Treat `FDI_FOO=""` as "not set" rather than as the value `""`.

    `docker/compose.yml` passes every FDI_ variable through unconditionally
    (`FDI_EMBED_DIM: ${FDI_EMBED_DIM}`), so a variable the operator never put in
    their `.env` reaches the process as an empty string rather than being
    absent. Nothing typed can parse that: `embed_dim` raises `unable to parse
    string as an integer`, and a complex field like `cors_origins` fails even
    earlier, inside the JSON decoder, as a `SettingsError` that names no fix.

    The result was a stack that refused to boot over a dozen settings which all
    have working defaults -- and the operator's only clue was a pydantic
    traceback. Filtering here, in `_load_env_vars`, is what makes this work for
    complex fields too: it runs BEFORE the JSON decode that would otherwise
    raise.

    Deliberately `== ""` and not `.strip() == ""`: a variable set to a single
    space is someone doing something odd on purpose, and should still fail
    loudly rather than be silently discarded.
    """

    def _load_env_vars(self) -> Mapping[str, str | None]:
        return {k: v for k, v in super()._load_env_vars().items() if v != ""}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="FDI_",
        env_file=None,      # already the default; explicit so the intent is unmissable
        case_sensitive=False,
        extra="forbid",     # a typo'd env var must fail loudly, not be ignored
    )

    database_url: str
    broker_url: str
    result_backend: str

    s3_endpoint: str
    # Host-reachable endpoint used ONLY for presigning download URLs, distinct from
    # s3_endpoint (the in-network address put/get connect to). A presigned URL embeds
    # the endpoint its signing client was built with; under Compose that is
    # `minio:9000`, a name only the Docker network resolves, so the URL fails to
    # resolve in a host browser -- the one field a UI needs (the download link) is
    # dead. Set this to e.g. `localhost:9000` to sign URLs a host can fetch. Defaults
    # to None: where the in-network address IS reachable by clients (single-host prod,
    # tests), presigning falls back to s3_endpoint and this is a no-op.
    s3_public_endpoint: str | None = None
    # Scheme of presigned URLs, distinct from s3_secure (the in-network hop). Behind
    # the production same-origin edge the store is reached over plain http at
    # minio:9000, but the browser fetches `https://<domain>/<bucket>/...` -- an http
    # link there is mixed content. None = follow s3_secure (dev, tests).
    s3_public_secure: bool | None = None
    s3_access_key: str
    s3_secret_key: str
    s3_bucket: str = "artifacts"
    s3_secure: bool = False

    worker_concurrency: int = 2
    log_level: str = "INFO"
    artifact_url_ttl_seconds: int = 3600
    max_upload_mb: int = 50

    # Azure Document Intelligence. Endpoint/key default to None (not required) so
    # the stack boots without Azure configured; the OCR stage using them is wired
    # separately. See docker/compose.yml x-backend-env and .env.example.
    azure_di_endpoint: str | None = None
    azure_di_key: str | None = None
    azure_di_model: str = "prebuilt-layout"
    azure_di_api_version: str = "2024-11-30"
    azure_di_polling_timeout_s: int = 600

    # Azure OpenAI (GPT). Endpoint/key default to None so the stack boots without
    # it configured; the semantic stage using them is wired separately. See
    # docker/compose.yml x-backend-env and .env.example. Real values come from the
    # sibling D:\FinancialDocIntelligence\.env (there named bare GPT_*), renamed
    # on the way in: GPT_SUBSCRIPTION_KEY -> FDI_GPT_KEY, GPT_ENDPOINT ->
    # FDI_GPT_ENDPOINT, GPT_DEPLOYMENT -> FDI_GPT_DEPLOYMENT, GPT_MODEL_NAME ->
    # FDI_GPT_MODEL, GPT_API_VERSION -> FDI_GPT_API_VERSION.
    gpt_endpoint: str | None = None
    gpt_key: str | None = None
    gpt_deployment: str = "gpt-4o"
    gpt_model: str = "gpt-4o"
    gpt_api_version: str = "2024-10-21"

    # BGE-small embeddings (fastembed, local CPU/ONNX). Swapped in at SP-13b,
    # replacing SP-13's Azure OpenAI embedding backend -- BAAI/bge-small-en-v1.5
    # runs locally, so there is no endpoint/key/api_version to configure, unlike
    # azure_di_*/gpt_*. embed_dim is the model's native output size (384) and is
    # NOT sent to fastembed as a request parameter (unlike Azure's `dimensions=`
    # truncation option, which fastembed has no equivalent of) -- it is
    # provenance/documentation only, plus what MilvusVectorStore.from_settings
    # (SP-14) reads to size the Milvus collection. Change it only alongside
    # embed_model, and only to a value that model actually produces.
    embed_model: str = "BAAI/bge-small-en-v1.5"
    embed_dim: int = 384
    # Milvus (vector index, SP-14). URI defaults to None so the stack boots
    # without Milvus configured (the `vector` Compose profile is opt-in, never
    # part of the default stack); the index stage and the /search route using it are wired
    # separately. See docker/compose.yml x-backend-env and .env.example.
    # .env.example ships a REAL working value here (self-hosted via Compose);
    # Milvus standalone has no bootstrap credential of its own to keep in sync,
    # so there is no auth pairing to get wrong. Dimension is deliberately NOT
    # a separate Milvus-specific field: the collection is created with
    # FDI_EMBED_DIM (SP-13) -- the same
    # dimensionality the embedder actually produces -- so a second,
    # independently-set "Milvus dim" can never silently disagree with it.
    milvus_uri: str | None = None
    # Schema v2 (RT-9): dense vector + BM25 sparse vector + stored text. The
    # BM25 Function cannot be added to an existing collection, so the cutover
    # is a NEW collection rather than an alter -- `fdi_sections` is left
    # in place, which makes rollback a one-line revert of this default.
    # Schema v3 (S4, ADR-0005) adds filterable `basis`/`kind` scalars -- again
    # a NEW collection, populated by `fdi-retrieval reindex` (index stage v4).
    milvus_collection: str = "fdi_chunks_v3"

    # Cross-document entity resolution (SP-16). Cosine-similarity threshold for
    # single-linkage clustering of whole-document embedding vectors: two documents
    # join the same entity when their vectors are cosine-similar at or above this.
    # 0.85 balances recall (a company's filings across years cluster together)
    # against precision (distinct companies stay apart); tune against real data via
    # this var without a redeploy, or per-request via POST /entities/resolve's body.
    entity_sim_threshold: float = 0.85

    # Browser origins allowed to read this API's responses cross-origin. The
    # default is the Next.js dev server (SP-1/SP-18) -- the exact value that
    # was hardcoded in fdi.main until SP-19 -- so an unset environment
    # behaves identically to before.
    #
    # This is a REPLACEMENT, not an extension: setting it drops localhost:3000
    # unless it is listed again. An allowlist that only ever grows is not an
    # allowlist, and a production deployment must be able to say "only this
    # origin".
    #
    # pydantic-settings parses a complex-typed field from the environment as
    # JSON, so the variable is a JSON array -- `FDI_CORS_ORIGINS=["https://
    # fdi.example"]`, not a comma-separated string. Never default this to
    # ["*"]: a wildcard passes every happy-path CORS test while granting every
    # site on the internet read access to this API from a victim's browser
    # (see tests/unit/test_cors.py's unlisted-origin test).
    cors_origins: list[str] = ["http://localhost:3000"]

    # The field-extraction schema document the FOG stages and the fact
    # projection load (editable through /schema). Always has a working default -- the schema ships
    # in the repo -- so, like azure_di_model/embed_model, this is inert
    # config: present in the trio for discoverability/override, not because
    # the stack needs it set to boot.
    # The default is computed from THIS module's own location (_REPO_ROOT
    # above), not a bare repo-root-relative string -- see backend/
    # Dockerfile's COPY of this exact file into the image's WORKDIR for the
    # deployed-image side of making the default resolve.
    extraction_schema_path: str = str(_default_schema_path())

    # Extraction schemas (S3, ADR-0004). The FDI standard schema is IMPORTED
    # from this document -- at API start-up when no standard schema exists
    # yet, and as its next version by `fdi-admin import-standard-schema` --
    # never hand-edited in the database.
    standard_schema_path: str = str(_default_standard_schema_path())
    # Registry R4 (#120): the S1 benchmark the `llm_eval` job runs a draft's
    # eval on. Its ground truth is two levels up (`<groundtruth>/benchmark/
    # <version>` -> `<groundtruth>`), where the FOG-mapping eval reads the
    # hand-keyed statements. Optional: defaults to the shipped v0.
    benchmark_dir: str = str(_default_benchmark_dir())
    # How many Reports one Extraction run may cover: each costs at least one
    # model call per stale retrieval group, so this bounds a request's spend.
    extraction_run_max_reports: int = Field(default=10, ge=1, le=50)
    # The most Fields one model call asks for, and how often the ones a reply
    # leaves out are asked for again (#184,
    # fdi.modules.extraction.domain.batches). A smaller call sends the same
    # context more often, so it costs more input tokens.
    extraction_max_fields_per_call: int = Field(default=110, ge=1)
    extraction_follow_up_rounds: int = Field(default=2, ge=0, le=5)

    # Costing (docs/superpowers/specs/2026-07-28-costing-feature-design.md).
    # OCR is billed 1 INR/page flat. LLM is billed per Azure OpenAI's own
    # $/M-token pricing, converted to INR at READ time (never persisted per
    # event -- a rate change here recomputes every historical total, by
    # design: spec decision 2). usd_to_inr_rate is a static configured
    # value, not fetched from any FX API (spec sec 6, explicitly deferred).
    ocr_cost_per_page_inr: float = 1.0
    llm_input_cost_per_mtok_usd: float = 2.5
    llm_output_cost_per_mtok_usd: float = 10.0
    usd_to_inr_rate: float = 95.0

    # Authentication (ADR-0002: app-level JWT gate, Gated demo). The access
    # token is a signed JWT (~15 min); the refresh token is an opaque server-
    # side-remembered secret in an httpOnly cookie (~30 days, rotated on each
    # use). auth_secret signs the access token and MUST be injected at runtime
    # -- REQUIRED with no default because a default would be a signing secret
    # baked into the image, the exact thing ADR-0002 forbids. Lifetimes are
    # policy, so they are settings: a demo can shorten them without a rebuild.
    auth_secret: str
    auth_access_ttl_seconds: int = 900
    auth_refresh_ttl_seconds: int = 2_592_000
    # The refresh cookie's Path: the PUBLIC path of the /auth routes as the
    # browser sees them. "/auth" when the browser talks to the API directly
    # (dev compose); "/api/auth" behind the same-origin edge, which strips
    # /api before the request arrives -- a cookie scoped to the backend's
    # internal path would never be sent back by the browser (T4).
    auth_cookie_path: str = "/auth"

    # Sentry error monitoring (productionization T8, Gated demo). None/empty =
    # monitoring OFF, cleanly: fdi.observability.sentry returns before the SDK
    # initialises, so boot and behaviour are unchanged. The DSN identifies a
    # project's ingest endpoint and is set per deployment, not per image --
    # like every FDI_ var it is injected at runtime and never baked in.
    sentry_dsn: str | None = None

    # Atlas (ADR-0029): with both set, correcting an Extracted value needs
    # Atlas's permission. Unset: a correction takes effect at once.
    atlas_endpoint: str | None = None
    atlas_api_key: str | None = None

    # LLM observability O3 (ADR-0024): the self-hosted Langfuse that LLM
    # traces (with content) are exported to over OTLP. All optional: with any
    # of host/public key/secret key unset the exporter is off and nothing
    # changes. The host is the `fdi-obs` stack's web service as the app
    # reaches it (e.g. http://langfuse-web:3000 on the fdi-obs-net network).
    langfuse_host: str | None = None
    langfuse_public_key: str | None = None
    langfuse_secret_key: str | None = None
    # Langfuse's `environment` on every trace: the only two environments.
    env: Literal["local", "prod"] = "local"
    # Langfuse's `release` (the build's git sha), when the build sets it.
    release: str | None = None
    # How long Langfuse keeps traces (`fdi-agent purge-langfuse`; the
    # self-hosted edition has no retention setting of its own). Matches the
    # agent-activity retention: traces hold Invitee questions and Report text.
    langfuse_retention_days: int = Field(default=180, ge=1)
    # Where an operator opens the Langfuse UI (for printed trace links); the
    # app reaches the API at `langfuse_host`.
    langfuse_ui_url: str = "http://localhost:9516"

    # The time zone of the times in messages about a Report ("Trying again at 14:05").
    display_time_zone: str = "Asia/Kolkata"

    # Per-Invitee rate limits (productionization T7): they bound what one
    # Invitee can spend on Azure. Checked when a job is submitted
    # (fdi.modules.jobs.limits). Two daily quotas, counted in Postgres in a fixed
    # window aligned to the epoch (86400 s => resets at 00:00 UTC):
    # submissions to the expensive job routes (/ask, /eval, Extraction runs
    # and research reports share one quota), and uploads. Plus a cap on
    # expensive jobs in flight (queued or running) at once, counted from
    # api_job itself. A job that has not changed status for
    # stale_job_seconds no longer counts, so a lost worker cannot lock an
    # Invitee out for good -- the trade-off being that a job legitimately
    # running longer than that stops holding its slot (workers set no task
    # time limit to pair it with).
    rate_limit_jobs_per_day: int = Field(default=50, ge=1)
    rate_limit_uploads_per_day: int = Field(default=20, ge=1)
    # Retries of a Report's processing: each may be paid for again.
    rate_limit_retries_per_day: int = Field(default=20, ge=1)
    rate_limit_max_concurrent_jobs: int = Field(default=1, ge=1)
    rate_limit_window_seconds: int = Field(default=86_400, ge=1)
    rate_limit_stale_job_seconds: int = Field(default=7_200, ge=1)

    # The agent runtime (S6, ADR-0008). Every field defaulted: an operator
    # who sets none gets design §4.1's budgets.
    #
    # Execution budget of one Agent run. Snapshotted onto the run when it is
    # submitted, so changing these never re-budgets a run in flight.
    agent_max_steps: int = Field(default=12, ge=1)
    agent_max_dispatches: int = Field(default=10, ge=1)
    agent_max_tool_calls_per_task: int = Field(default=8, ge=1)
    agent_max_parallel_tasks: int = Field(default=3, ge=1)
    agent_max_retries_per_task: int = Field(default=2, ge=0)
    agent_max_tokens: int = Field(default=300_000, ge=1)
    agent_wall_clock_seconds: int = Field(default=900, ge=1)
    # `/ask`'s tool-call cap, which differs from the specialist default on
    # purpose: today's loop is bounded by rounds only, and 4 of the 96 S1
    # baseline items made 9 calls -- a cap of 8 would change their answers.
    agent_ask_max_tool_calls: int = Field(default=25, ge=1)
    # A worker running a run (or an API job) renews its lease every quarter of
    # this; a lease older than this is a lost worker's, and the outbox relay
    # re-dispatches the run so it resumes from its last checkpoint.
    agent_lease_seconds: int = Field(default=120, ge=10)
    # Celery limits on the agent task -- a backstop above the wall-clock
    # budget, which ends a run cleanly long before these fire.
    agent_soft_time_limit_seconds: int = Field(default=1_200, ge=60)
    agent_time_limit_seconds: int = Field(default=1_260, ge=60)
    # How long a finished run's checkpoints are kept. The run's own record,
    # events and tool audit are kept regardless.
    agent_checkpoint_retention_days: int = Field(default=14, ge=1)
    # S8: an agent-driven extraction reading more Field x Report cells than
    # this asks the Invitee first (an Approval carrying the count).
    agent_extraction_approval_cells: int = Field(default=20, ge=0)
    # The outbox relay's poll interval.
    outbox_relay_interval_seconds: float = Field(default=2.0, gt=0)
    # The relay ends itself, to be started again, when none of its statements or duties
    # has ended for this long although Postgres answers.
    relay_stuck_after_seconds: float = Field(default=600.0, ge=60)

    # E2 (#216): a worker running a step of a Report renews its claim on it every quarter
    # of this; one older than this is a lost worker's, and the relay queues the step
    # again. Its own setting, apart from the agent's.
    step_lease_seconds: int = Field(default=120, ge=30)
    # How many steps may run at once, over every Report and worker.
    step_limit_total: int = Field(default=2, ge=1)
    # Two lanes in place of one (#232): the steps that wait for Azure (`ocr`, `semantic`,
    # `fog_mapping`) get a queue and a limit of their own, and so do the others. It needs
    # the worker of the compose profile `lanes`; `step_limit_total` is not used then.
    split_lanes: bool = False
    step_limit_azure: int = Field(default=2, ge=1)
    step_limit_steps: int = Field(default=2, ge=1)
    # A step no worker has started this long after it was sent is sent again.
    step_resend_after_seconds: int = Field(default=300, ge=30)
    # After this many seconds the step's process is killed.
    step_time_limit_ocr_seconds: int = Field(default=1_800, ge=60)
    step_time_limit_semantic_seconds: int = Field(default=14_400, ge=60)
    step_time_limit_default_seconds: int = Field(default=3_600, ge=60)
    # E2 (#218): how many times a step may fail in each way before it stops. What is
    # refused is never tried again, so it has no setting.
    step_attempts_rate_limited: int = Field(default=5, ge=1)
    step_attempts_unavailable: int = Field(default=5, ge=1)
    step_attempts_worker_lost: int = Field(default=3, ge=1)
    step_attempts_timed_out: int = Field(default=2, ge=1)
    step_attempts_resource: int = Field(default=3, ge=1)
    step_attempts_uncertain_charge: int = Field(default=2, ge=1)  # one repeat: it costs money
    step_attempts_code_error: int = Field(default=2, ge=1)
    # How many times in all, for a step that fails now in one way, now in another.
    step_attempts_total: int = Field(default=8, ge=1)
    # The longest wait before the second attempt. Each later one is four times as long, up
    # to the longest.
    step_retry_first_wait_seconds: float = Field(default=30.0, gt=0)
    step_retry_longest_wait_seconds: float = Field(default=900.0, gt=0)
    # E2 (#219): a service that fails this many steps in a row, or asks for a longer wait
    # than this, counts as away. The steps that need it then wait and use no attempt,
    # while one of them at a time tries it: first after the first cooldown, then after
    # twice as long each time. A step that has waited for the longest outage stops.
    circuit_breakers_enabled: bool = True
    circuit_breaker_failures: int = Field(default=3, ge=1)
    circuit_breaker_long_wait_seconds: float = Field(default=60.0, gt=0)
    circuit_breaker_first_cooldown_seconds: float = Field(default=30.0, gt=0)
    circuit_breaker_longest_cooldown_seconds: float = Field(default=600.0, gt=0)
    circuit_breaker_longest_outage_seconds: float = Field(default=86_400.0, gt=0)
    # The relay's check for Processing runs with nothing queued or running.
    repair_check_enabled: bool = True
    repair_check_interval_seconds: float = Field(default=300.0, gt=0)

    # S10 (#39): the one model-call policy every Azure OpenAI client uses
    # (fdi.infrastructure.llm.model_policy). The SDK's own retries are off; these are.
    # A call is retried on 429, 5xx, timeouts and dropped connections --
    # never on a 4xx that says the request itself is wrong.
    model_timeout_seconds: float = Field(default=60.0, gt=0)
    model_max_attempts: int = Field(default=4, ge=1)
    model_backoff_base_seconds: float = Field(default=1.0, gt=0)
    model_backoff_cap_seconds: float = Field(default=30.0, gt=0)
    # A Retry-After longer than this is not waited out: the call gives up.
    model_retry_after_max_seconds: float = Field(default=60.0, gt=0)
    # Model-call retries one Agent run may spend, across all its calls
    # (snapshotted onto the run's budget like every other limit).
    agent_max_model_retries: int = Field(default=8, ge=0)

    # S10: a per-Invitee daily spend cap on Agent runs and Extraction runs,
    # in INR at the configured token prices, checked at submit and enforced
    # mid-run through the run's budget. 0 turns it off. The default is
    # sized from S1's baseline (~INR 6.6 per answered question): about 75
    # questions a day.
    daily_cost_cap_inr: float = Field(default=500.0, ge=0)

    # S10: OpenTelemetry tracing, exported to Sentry (ADR-0015). Agent runs
    # are always traced; this fraction of plain API requests is.
    trace_sample_ratio: float = Field(default=0.1, ge=0, le=1)
    # Debug only: put prompts, answers and tool arguments on spans. Never on
    # in a deployment that serves Invitees (design §13.5).
    trace_content: bool = False
    # LLM observability O2 (ADR-0024): model prompts and replies, and tool
    # arguments, on the spans meant for the self-hosted Langfuse. Sentry
    # never receives them (its before_send_transaction scrubber removes
    # every content key). Each content attribute is capped at this many
    # characters and marked `[TRUNCATED n chars]` when cut.
    llm_trace_content: bool = True
    llm_trace_content_max_chars: int = Field(default=200_000, ge=1_000)

    # S10: operator alerts (stuck runs, outbox backlog, error rate, spend),
    # checked by the outbox relay and `fdi-agent health`.
    alert_stuck_run_heartbeats: int = Field(default=3, ge=1)
    alert_outbox_backlog: int = Field(default=100, ge=1)
    alert_outbox_age_seconds: int = Field(default=300, ge=1)
    alert_error_rate: float = Field(default=0.25, gt=0, le=1)
    alert_error_rate_min_runs: int = Field(default=8, ge=1)
    alert_error_window_minutes: int = Field(default=60, ge=1)
    alert_daily_spend_inr: float = Field(default=5_000.0, ge=0)
    alert_cooldown_seconds: int = Field(default=1_800, ge=0)
    # LLM observability O1: model-call and run-quality alerts, over the same
    # window. All optional (a new REQUIRED setting breaks every stub Settings).
    alert_llm_failure_rate: float = Field(default=0.10, gt=0, le=1)
    alert_llm_retry_rate: float = Field(default=0.25, gt=0, le=1)
    alert_llm_min_calls: int = Field(default=20, ge=1)
    alert_zero_tool_research_rate: float = Field(default=0.20, gt=0, le=1)
    alert_zero_tool_research_min_runs: int = Field(default=5, ge=1)
    alert_policy_replaced_rate: float = Field(default=0.30, gt=0, le=1)
    alert_policy_replaced_min_runs: int = Field(default=5, ge=1)
    # E2 (#226): steps of report processing that stopped in the last so many hours; a
    # service that is away for longer than a blip; and a step that cannot be started or
    # has lost its worker, or no step starting at all, for longer than this.
    alert_stopped_steps_hours: int = Field(default=24, ge=1)
    alert_service_unavailable_seconds: int = Field(default=300, ge=0)
    alert_processing_wait_seconds: int = Field(default=3_600, ge=60)
    # Run events and the tool audit are kept this long after a run ends,
    # then summarised onto the run and deleted.
    agent_activity_retention_days: int = Field(default=180, ge=1)

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """Swap the env source for one that reads `FOO=""` as unset.

        Order is otherwise untouched, and `dotenv_settings` stays inert because
        `env_file=None` -- see this class's model_config.
        """
        return (
            init_settings,
            _EmptyIsUnsetEnvSource(settings_cls),
            dotenv_settings,
            file_secret_settings,
        )

    @field_validator("display_time_zone")
    @classmethod
    def _time_zone_exists(cls, name: str) -> str:
        try:
            ZoneInfo(name)
        except (ValueError, OSError, ZoneInfoNotFoundError) as exc:
            raise ValueError(f"FDI_DISPLAY_TIME_ZONE: no time zone {name!r}") from exc
        return name

    @model_validator(mode="after")
    def _atlas_is_whole(self) -> "Settings":
        # Half a configuration must not silently mean "no approval needed".
        if (self.atlas_endpoint is None) != (self.atlas_api_key is None):
            raise ValueError("set both FDI_ATLAS_ENDPOINT and FDI_ATLAS_API_KEY, or neither")
        return self

    @model_validator(mode="after")
    def _reject_unknown_fdi_env_vars(self) -> "Settings":
        """Fail loudly on a typo'd FDI_ variable.

        `extra="forbid"` does NOT cover this. pydantic-settings resolves env vars
        by PULL -- for each declared field it looks up that field's env var -- so
        it never sees an FDI_ key that maps to no field, and `extra="forbid"` only
        polices the merged dict, which such a key never enters. Verified against
        pydantic_settings/sources/base.py. `extra="forbid"` therefore only guards
        constructor kwargs, and this app always constructs Settings() with none.

        Without this scan, `FDI_WORKER_CONCURRENCE=8` is silently ignored and the
        default of 2 is used -- the exact silent misbehaviour this class exists to
        prevent. (A typo on a REQUIRED field happens to fail anyway via
        `Field required`, which is easy to mistake for proof that this is covered.)
        """
        known = {f"FDI_{name}".upper() for name in type(self).model_fields}
        stray = sorted(
            k for k in os.environ
            if k.upper().startswith("FDI_")
            and k.upper() not in known
            and k.upper() not in RETIRED_FDI_ENV_VARS
        )
        if stray:
            raise ValueError(
                f"Unknown FDI_ environment variable(s): {stray}. "
                f"Known: {sorted(known)}. Fix the typo, or remove the variable."
            )
        return self


# Variables of settings that were REMOVED, tolerated (ignored) by the unknown-
# variable check so an existing .env keeps booting after the upgrade. Delete
# the lines from .env at leisure; a typo'd LIVE variable still fails loudly.
RETIRED_FDI_ENV_VARS: frozenset[str] = frozenset({
    # Neo4j, replaced by Postgres for the structure graph (ADR-0026, #133).
    "FDI_NEO4J_URI", "FDI_NEO4J_USER", "FDI_NEO4J_PASSWORD",
    # The daily quotas left Redis for Postgres (#230).
    "FDI_RATE_LIMIT_REDIS_URL",
})


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
