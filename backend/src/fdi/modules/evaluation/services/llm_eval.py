"""The `llm_eval` job (registry R4, #120; spec docs/superpowers/specs/
2026-12-02-prompt-model-registry-design.md sec 5.4): run the eval that covers
a draft's operation, for live AND for the draft on the same items, and decide
the strict no-drop verdict (`fdi.modules.llmops.domain.gate.regression`).

    start_eval   the admin's request: validate the draft, resolve what will
                 run (`plan`), estimate its cost, and write the
                 `llm_eval_run` row, its `llm_eval` API job and the job's
                 outbox row in the CALLER's transaction (Audit event too)
    run_eval     the job body: pin both sides, run them, score them, write
                 the verdict, the scores and a Markdown report

Two evals (`fdi.modules.llmops.domain.gate.EVAL_FOR`):

* **S1** -- for each benchmark item of the plan's kinds, TWO supervisor runs
  (the `/ask` graph): one pinned to live (no overrides), one with
  `llm_overrides` naming the draft. Each run has its own child `api_job` of
  kind `llm_eval` -- the only kind whose overrides `AgentRunService` honours
  (spec sec 2) -- whose result is the `/ask` body, read exactly as the S1
  harness reads it (`fdi.modules.evaluation.domain.ask_result`), then `score_run` per side. The
  runs are owned by the admin who started the eval, so their spend counts
  against that admin's daily cap and shows in `fdi-agent costs`; their ledger
  rows carry `eval_`-prefixed sources (`usage.EVAL_SOURCE_PREFIX`). The runs
  are READ-ONLY: every write tool answers "not available in an eval run"
  (`agent_tool_registry.eval_refusal`), and the supervisor records no Research
  session, Findings or report -- an eval compares answers, it never changes
  FDI's data. A child run is submitted with what `/ask` submits
  (`{"question": ...}`), plus the draft's overrides on the draft side, and is
  keyed by (eval, side, item): a redelivered eval reuses it, never pays twice.
  Item by item, both sides together; the job waits by polling `agent_run`
  status every `poll_interval` seconds (5 s) for at most
  `child_timeout_seconds` per item -- the worker sets twice the agent's wall
  clock plus 5 minutes of queueing (35 min at the defaults). A pair not
  finished by then is cancelled and the eval FAILS, so the worker is never
  blocked for longer than items x that timeout.

* **FOG** -- for each ground-truth issuer, the `fog_mapping` stage body runs
  on the Report's `fog_objects` artifact, once on live's pin and once on the
  draft's. `run_stage` is NOT reused: it writes a `stage_run` row under the
  document and pins live itself, and an eval must never touch live keys or
  rows (spec sec 2). The stage body is pure over its context, so it is
  called directly and its output stored under `eval/<eval id>/<side>/...`
  only. Nothing after it runs: no `fog_reason`, no fact projection, no
  graph load or Milvus. Scored with `score_document` against the hand-keyed
  statements, one item per ground-truth value.

The optional LLM judge never gates: it runs only when `include_judge`, on
the pinned `eval_judge` prompt and `eval.judge` model, and its scores are
only shown.

An eval whose live side is degraded (the registry was unreadable, so live
was served from a stale cache or the code) FAILS with "live side degraded"
and no verdict: comparing a draft with a stand-in for live proves nothing.
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import MappingProxyType
from typing import Any, Final, Literal, Protocol, cast

import structlog
from sqlalchemy import ColumnElement, and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from fdi.infrastructure.storage.artifact_store import ArtifactStore
from fdi.modules.agents import (
    AgentClient,
    AgentRunRepository,
    AgentRunService,
    GraphSpec,
    RunRejected,
)
from fdi.modules.agents.domain.runtime import TERMINAL_RUN_STATUSES, Budget, RunStatus, StopReason
from fdi.modules.agents.models import AgentRunRow
from fdi.modules.audit import record_audit
from fdi.modules.audit.domain.events import ActorKind, AuditPath
from fdi.modules.documents import DocumentRepository, RegistryRepository, StageContext
from fdi.modules.documents.domain.keys import artifact_key, derived_input_hash
from fdi.modules.evaluation.domain.answer_scoring import EndpointAnswer, EvalReport, score_run
from fdi.modules.evaluation.domain.ask_result import answer_from_ask_result
from fdi.modules.evaluation.domain.benchmark import (
    Benchmark,
    BenchmarkError,
    BenchmarkItem,
    combine_benchmarks,
)
from fdi.modules.evaluation.domain.judge import (
    JUDGE_PROMPT,
    ItemJudgement,
    JudgeReport,
    judge_error,
    judge_messages,
    not_judged,
    parse_judgement,
    summarise_judgements,
)
from fdi.modules.evaluation.domain.scoring import (
    GroundTruth,
    facts_from_fog,
    parse_groundtruth,
    score_document,
)
from fdi.modules.extraction import load_schema
from fdi.modules.identity.models import AppUser
from fdi.modules.jobs import (
    TOPIC_API_JOB,
    JobHandlerRegistry,
    JobRef,
    JobRejected,
    JobRepository,
    LeaseKeeper,
    OutboxRepository,
    api_job_message,
)
from fdi.modules.jobs.models import ApiJob
from fdi.modules.llmops import (
    ABANDONED,
    EVAL_DEADLINE_SECONDS,
    MODEL_SUBJECT,
    PROMPT_SUBJECT,
    UNFINISHED,
    LlmRegistry,
    LlmRegistryRepository,
    NotAdmin,
    Overrides,
    PinnedVersions,
    draft_fingerprint,
    eval_past_deadline,
    operation_for,
)
from fdi.modules.llmops.domain.gate import (
    EVAL_FOR,
    LLM_EVAL_JOB,
    EvalPlan,
    EvalSide,
    KindScores,
    Verdict,
    prompts_of,
    regression,
)
from fdi.modules.llmops.models import LlmEvalRun
from fdi.modules.research import SUPERVISOR_GRAPH
from fdi.modules.usage import (
    DailySpendExceeded,
    SpendCap,
    UsagePrices,
    admit_spend,
    spend_today,
    usage_cost_usd,
)
from fdi.modules.usage.models import LlmUsageEvent
from fdi.observability import tracing
from fdi.platform.config import Settings, get_settings
from fdi.shared.llm.call import Operation
from fdi.shared.llm.usage import EVAL_SOURCE_PREFIX, UsageAccumulator

log = structlog.get_logger(__name__)

EvalKind = Literal["prompt", "model"]
Side = Literal["live", "draft"]
SIDES: Final[tuple[Side, Side]] = ("live", "draft")

EVAL_KEY_PREFIX: Final = "eval/"
EVAL_STARTED: Final = "llm_registry.eval_started"
EVAL_FINISHED: Final = "llm_registry.eval_finished"
JUDGE_SOURCE: Final = "eval_judge"
FOG_STAGE: Final = "fog_mapping"
# How many recent runs (or Reports, or judge calls) the estimate averages.
RECENT: Final = 20
# `start_eval`'s transaction-scoped advisory lock (Task 5.0): two admins
# starting an eval at once both read "no eval in flight" without it. Any
# fixed bigint; "FDIEVAD" in ASCII.
EVAL_START_LOCK: Final = 0x46444945564144
NEVER_EXERCISED: Final = "the draft was never exercised by the eval's items"
SPEND_CAP_REACHED: Final = "spend cap reached during eval"
LIVE_MOVED: Final = "live moved during eval"
# Ground-truth issuer -> the doc_key of its Report (docs/groundtruth/README.md:
# REMC's Report is historically keyed `rites-2024-25`).
ISSUER_DOC_KEYS: Final[Mapping[str, str]] = MappingProxyType(
    {"TCS": "tcs-2025-26", "RIL": "ril-2025-26", "REMC": "rites-2024-25"})

Publish = Callable[[Sequence[str]], Awaitable[None]]


class EvalRejected(ValueError):
    """The eval cannot be started; the message says why (the route's 4xx)."""


class EvalFailed(Exception):
    """The eval could not produce a verdict; the message is its `error`."""


class _LeaseGone(Exception):
    """The job's lease was lost: another worker runs this eval now, so this
    one stops and writes nothing more."""


@dataclass(frozen=True)
class EvalServices:
    """What the job body needs. The worker builds it from Settings
    (`fdi.workers.tasks`); tests from fakes.

    `publish(outbox_ids)` hands the child runs' outbox rows to the broker
    once committed (the outbox fast path); None leaves them to the relay.
    `schema` None loads the taxonomy schema as the stage worker does.
    `fog_reports` maps a ground-truth issuer to its Report's doc_key."""

    session_factory: async_sessionmaker[AsyncSession]
    store: ArtifactStore
    registry: LlmRegistry
    benchmark_dir: Path
    supervisor: GraphSpec
    base_budget: Budget
    spend_cap: SpendCap | None
    publish: Publish | None
    extractor: object | None
    judge_client: AgentClient | None
    schema: Mapping[str, object] | None
    extraction_schema_path: str
    prices: UsagePrices
    usd_to_inr: float
    code_revision: str | None
    poll_interval: float = 5.0
    child_timeout_seconds: float = 1_800.0
    fog_reports: Mapping[str, str] = field(default_factory=lambda: dict(ISSUER_DOC_KEYS))


@dataclass(frozen=True)
class EvalStarted:
    """What `start_eval` queued: the run row, and its job's outbox row id
    for the caller to publish after commit (`OutboxDispatcher.flush`)."""

    run: LlmEvalRun
    outbox_id: str


@dataclass(frozen=True)
class RecentCosts:
    """INR history the estimate averages: `item_inr` per S1 run (one side of
    one item) or per Report mapped by `fog_mapping`; `judge_inr` per judge
    call."""

    item_inr: Sequence[float]
    judge_inr: Sequence[float] = ()


# --------------------------------------------------------------------------
# Starting an eval
# --------------------------------------------------------------------------


def operation_of(kind: EvalKind, row: Any) -> Operation:
    """The Operation a draft row serves (`operation_for`): a model config's
    own; a prompt's by `PROMPT_OPERATION`."""
    op = operation_for(kind, row)
    if op is None:
        raise EvalRejected(f"prompt {row.prompt_name!r} serves no known operation")
    return op


def load_benchmark(directory: Path) -> Benchmark:
    """Every `*.json` kind file in `directory`, as one benchmark."""
    return combine_benchmarks(
        [(p.name, json.loads(p.read_text(encoding="utf-8")))
         for p in sorted(directory.glob("*.json"))],
        where=str(directory))


def groundtruth_dir(benchmark_dir: Path) -> Path:
    """`<groundtruth>/benchmark/<version>` -> `<groundtruth>`."""
    return benchmark_dir.parents[1]


def resolve_plan(covering: EvalPlan, benchmark_dir: Path, *,
                 include_judge: bool) -> dict[str, object]:
    """What the eval will run, fixed at start: S1 item ids of the covering
    kinds (in benchmark order) and those the judge would read; FOG issuers."""
    if covering.kind == "fog":
        return {"kind": "fog", "subset": list(covering.subset),
                "items": list(covering.subset), "judged_items": [],
                "include_judge": False}
    try:
        benchmark = load_benchmark(benchmark_dir)
    except (BenchmarkError, OSError, ValueError) as exc:
        raise EvalRejected(f"the benchmark cannot be read: {exc}") from exc
    items = [i for i in benchmark.items if i.kind in covering.subset]
    if not items:
        raise EvalRejected(f"the benchmark has no items of kinds {list(covering.subset)}")
    return {"kind": "s1", "subset": list(covering.subset),
            "benchmark_version": benchmark.version, "items": [i.id for i in items],
            "judged_items": [i.id for i in items if i.gold.required_claims],
            "include_judge": include_judge}


def estimate_eval_inr(plan: Mapping[str, object], recent_costs: RecentCosts) -> float:
    """Expected spend: the mean recent per-item cost x the plan's items x 2
    sides, plus -- when the judge is selected -- the mean recent judge call
    x judged items x 2 sides. With no history to average a part counts 0.0:
    the estimate is then unknown rather than free, and the screen should say
    so (`recent_costs` empty)."""

    def mean(values: Sequence[float]) -> float:
        return sum(values) / len(values) if values else 0.0

    items = plan.get("items")
    judged = plan.get("judged_items")
    n_items = len(items) if isinstance(items, list) else 0
    n_judged = len(judged) if isinstance(judged, list) and plan.get("include_judge") else 0
    return (mean(recent_costs.item_inr) * n_items * 2
            + mean(recent_costs.judge_inr) * n_judged * 2)


async def recent_costs(session: AsyncSession, kind: str, *, prices: UsagePrices,
                       usd_to_inr: float) -> RecentCosts:
    """The history `estimate_eval_inr` averages, from the usage ledger: the
    cost of each of the latest completed supervisor runs (S1), or of each of
    the latest `fog_mapping` stage runs (FOG), and of the latest judge calls."""
    e = LlmUsageEvent
    cost = func.sum(usage_cost_usd(e, prices))
    if kind == "s1":
        stmt = (select(cost).select_from(e)
                .join(AgentRunRow, AgentRunRow.id == e.agent_run_id)
                .where(AgentRunRow.graph == SUPERVISOR_GRAPH,
                       AgentRunRow.status == RunStatus.COMPLETED.value)
                .group_by(e.agent_run_id).order_by(func.max(e.created_at).desc())
                .limit(RECENT))
    else:
        stmt = (select(cost).where(e.source == FOG_STAGE, e.stage_run_id.is_not(None))
                .group_by(e.stage_run_id).order_by(func.max(e.created_at).desc())
                .limit(RECENT))
    items = [float(usd) * usd_to_inr for usd in (await session.execute(stmt)).scalars()]
    judge = await RegistryRepository(session).recent_llm_cost_usd(
        JUDGE_SOURCE, limit=RECENT, prices=prices)
    return RecentCosts(item_inr=items, judge_inr=[usd * usd_to_inr for usd in judge])


async def _draft_row(session: AsyncSession, kind: str, row_id: str) -> Any:
    repo = LlmRegistryRepository(session)
    if kind == "prompt":
        return await repo.prompt_by_id(row_id)
    if kind == "model":
        return await repo.model_by_id(row_id)
    raise EvalRejected(f"kind must be 'prompt' or 'model', not {kind!r}")


async def start_eval(
    session: AsyncSession,
    *,
    draft_row_id: str,
    kind: str,
    include_judge: bool,
    user_id: str,
    benchmark_dir: Path | None = None,
    settings: Settings | None = None,
) -> EvalStarted:
    """Queue the eval of a draft (admin only). Writes the run row (status
    `queued`), its `llm_eval` API job, the job's outbox row and an Audit
    event in the caller's transaction; the caller commits, then publishes the
    outbox row (`EvalStarted.outbox_id`; else the relay does).

    `NotAdmin` for a non-admin. `EvalRejected` when this is prod (spec sec
    5.8: no evals there), the row is not a draft, no eval covers its
    operation (it is approved on review alone), the benchmark cannot be
    read, another eval is still in flight (evals run one at a time), or the
    estimate is more than what is left of the admin's daily spend cap (the
    eval's spend counts against it, and a run the cap cuts short could hide
    a regression).

    "One at a time" holds under concurrency: the check runs under
    `EVAL_START_LOCK` (held until the caller's transaction ends, after its
    new row is visible). Before it, a run still queued or running past
    `EVAL_DEADLINE_SECONDS` is reaped -- marked failed with `ABANDONED` --
    so a lost worker's eval neither blocks the next one nor reads as
    running."""
    settings = settings or get_settings()
    if settings.env == "prod":
        raise EvalRejected("evals do not run in prod: evaluate in local, then promote")
    user = await session.get(AppUser, user_id)
    if user is None or not user.is_admin:
        raise NotAdmin("only an admin may evaluate a registry draft")
    row = await _draft_row(session, kind, draft_row_id)
    if row is None or row.status != "draft":
        raise EvalRejected(f"{draft_row_id} is not a {kind} draft")
    eval_kind = cast(EvalKind, kind)
    op = operation_of(eval_kind, row)
    covering = EVAL_FOR.get(op)
    if covering is None:
        raise EvalRejected(f"no eval covers {op.value}: it is approved on review alone")
    plan, estimate = await plan_and_estimate(
        session, covering, include_judge=include_judge, settings=settings,
        benchmark_dir=benchmark_dir)
    await session.execute(select(func.pg_advisory_xact_lock(EVAL_START_LOCK)))
    await reap_abandoned(session)
    in_flight = (await session.scalars(select(LlmEvalRun.id).where(
        LlmEvalRun.status.in_(UNFINISHED)).limit(1))).first()
    if in_flight is not None:
        raise EvalRejected(f"another eval is still running ({in_flight}); evals run one "
                           "at a time")
    remaining = await remaining_cap_inr(session, user_id, settings)
    if remaining is not None and estimate > remaining:
        raise EvalRejected(
            f"the eval is estimated at INR {estimate:.2f}, more than the INR "
            f"{remaining:.2f} left of your daily spend cap today")

    eval_id, job_id = str(uuid.uuid4()), str(uuid.uuid4())
    await JobRepository(session).create(job_id=job_id, user_id=user_id, kind=LLM_EVAL_JOB,
                                        params={"eval_id": eval_id}, correlation_id=eval_id)
    run = LlmEvalRun(
        id=eval_id, kind=kind, draft_row_id=row.id, operation=op.value, plan=plan,
        status="queued", include_judge=include_judge,
        estimate_inr=Decimal(str(round(estimate, 4))), api_job_id=job_id, created_by=user_id)
    session.add(run)
    await session.flush()
    outbox_id = await OutboxRepository(session).add(
        TOPIC_API_JOB, api_job_message(job_id, eval_id))
    name = row.prompt_name if kind == "prompt" else row.operation
    record_audit(
        session, action=EVAL_STARTED, path=AuditPath.REGISTRY,
        subject_type=PROMPT_SUBJECT if kind == "prompt" else MODEL_SUBJECT,
        subject_id=row.id, user_id=user_id, actor_kind=ActorKind.USER,
        summary=f"Started the {covering.kind.upper()} eval of {kind} {name} "
                f"draft v{row.version} ({len(cast(list[str], plan['items']))} items)",
        details={"eval_run_id": eval_id, "operation": op.value, "version": row.version,
                 "include_judge": include_judge, "estimate_inr": round(estimate, 2)},
    )
    log.info("llm_eval.started", eval_id=eval_id, operation=op.value, kind=kind)
    return EvalStarted(run=run, outbox_id=outbox_id)


async def plan_and_estimate(
    session: AsyncSession, covering: EvalPlan, *, include_judge: bool, settings: Settings,
    benchmark_dir: Path | None = None,
) -> tuple[dict[str, object], float]:
    """What an eval covered by `covering` would run (`resolve_plan`) and its
    INR estimate (`estimate_eval_inr` over the recent costs) -- what
    `start_eval` fixes at start, and what the screen shows before."""
    plan = resolve_plan(covering, benchmark_dir or Path(settings.benchmark_dir),
                        include_judge=include_judge)
    prices = UsagePrices.from_settings(settings)
    estimate = estimate_eval_inr(plan, await recent_costs(
        session, covering.kind, prices=prices, usd_to_inr=settings.usd_to_inr_rate))
    return plan, estimate


async def remaining_cap_inr(session: AsyncSession, user_id: str,
                            settings: Settings) -> float | None:
    """INR left of `user_id`'s daily spend cap today, or None when no cap is
    configured -- what an eval's estimate must fit in (`start_eval`)."""
    cap = SpendCap.from_settings(settings)
    if not cap.enabled:
        return None
    return (await spend_today(session, user_id, cap)).remaining_inr


async def reap_abandoned(session: AsyncSession) -> list[str]:
    """Mark every eval still queued or running past `EVAL_DEADLINE_SECONDS`
    failed with `ABANDONED` (an Audit event each), in the caller's
    transaction; their ids. The worker that ran one is gone -- a live one
    fails its eval at the deadline itself -- and a late `_finish` or `_fail`
    of it changes nothing (both write only a `running` row). FOR UPDATE
    re-checks the condition on a row another transaction just finished."""
    rows = list((await session.scalars(
        select(LlmEvalRun).where(LlmEvalRun.status.in_(UNFINISHED), eval_past_deadline())
        .with_for_update().execution_options(populate_existing=True))).all())
    for row in rows:
        row.status, row.verdict, row.error = "failed", None, ABANDONED
        row.finished_at = datetime.now(UTC)
        _audit_finished(session, row, f"failed without a verdict: {ABANDONED}")
        log.warning("llm_eval.abandoned", eval_id=row.id, created_at=str(row.created_at))
    if rows:
        await session.flush()
    return [r.id for r in rows]


# --------------------------------------------------------------------------
# Running an eval
# --------------------------------------------------------------------------


@dataclass
class _Eval:
    """One run of `run_eval`: the row's facts, both pins and what it spent."""

    id: str
    kind: EvalKind
    operation: Operation
    plan: Mapping[str, object]
    include_judge: bool
    owner: str
    api_job_id: str | None
    draft: Any
    live: PinnedVersions
    draft_pin: PinnedVersions
    overrides: Overrides
    lease: LeaseKeeper | None = None
    deadline: datetime | None = None
    job_ids: list[str] = field(default_factory=list)

    def check_lease(self) -> None:
        if self.lease is not None and self.lease.lost:
            raise _LeaseGone(self.id)

    def check_deadline(self) -> None:
        if self.deadline is not None and datetime.now(UTC) >= self.deadline:
            raise EvalFailed(f"the eval ran past its {EVAL_DEADLINE_SECONDS:g}s deadline")


@dataclass
class _SideResult:
    side: EvalSide
    detail: dict[str, object]


async def run_eval(eval_id: str, services: EvalServices, *,
                   lease: LeaseKeeper | None = None) -> None:
    """The job body: run the eval to `passed` or `failed`. An eval that
    cannot produce a verdict is `failed` with its `error` (never raised); an
    unexpected exception is recorded the same way, then re-raised so the job
    and Sentry see it. A row already finished is left alone (at-least-once
    delivery).

    Redelivery is idempotent per item: one left `running` by a lost worker is
    run again, but an S1 item side whose child run exists already (its child
    job is keyed by eval, side and item) is waited for, never submitted
    twice. `lease` is the job's: when it is lost between items (another
    worker holds the job), this delivery stops and writes nothing more."""
    async with services.session_factory() as s:
        row = await s.get(LlmEvalRun, eval_id)
        if row is None:
            raise LookupError(f"llm_eval_run {eval_id} not found")
        if row.status in ("passed", "failed"):
            log.info("llm_eval.already_finished", eval_id=eval_id, status=row.status)
            return
        row.status = "running"
        facts = (cast(EvalKind, row.kind), row.draft_row_id, Operation(row.operation),
                 dict(row.plan), row.include_judge, row.created_by, row.api_job_id)
        # The deadline `start_eval` reaps by: one value, never a per-worker knob.
        deadline = row.created_at + timedelta(seconds=EVAL_DEADLINE_SECONDS)
        await s.commit()
    kind, draft_row_id, op, plan, include_judge, owner, api_job_id = facts
    try:
        if owner is None:
            raise EvalFailed("the admin who started the eval no longer exists")
        ev = await _prepare(services, eval_id, kind, draft_row_id, op, plan, include_judge,
                            owner, api_job_id)
        ev.lease, ev.deadline = lease, deadline
        if plan.get("kind") == "s1":
            live, draft, extra = await _run_s1(services, ev)
        else:
            live, draft, extra = await _run_fog(services, ev)
        verdict = regression(live.side, draft.side)
        ev.check_lease()
        await _finish(services, ev, verdict=verdict, live=live, draft=draft, extra=extra)
    except _LeaseGone:
        log.warning("llm_eval.lease_lost", eval_id=eval_id)
    except EvalFailed as exc:
        await _fail(services, eval_id, str(exc), lease=lease)
    except Exception as exc:
        await _fail(services, eval_id, f"{type(exc).__name__}: {exc}", lease=lease)
        raise


async def _prepare(services: EvalServices, eval_id: str, kind: EvalKind, draft_row_id: str,
                   op: Operation, plan: Mapping[str, object], include_judge: bool,
                   owner: str, api_job_id: str | None) -> _Eval:
    """Pin both sides and record the exact versions they will run."""
    async with services.session_factory() as s:
        draft = await _draft_row(s, kind, draft_row_id)
        if draft is not None:
            s.expunge(draft)  # a snapshot: the rollback below must not expire it
        await s.rollback()
    if draft is None or draft.status != "draft":
        raise EvalFailed(f"the {kind} draft {draft_row_id} is no longer a draft")
    # A fresh read, never the resolver's cache: an eval must not start on
    # versions live already left (R4 final review M3).
    services.registry.on_notify()
    live = await services.registry.pin()
    if live.source != "registry":
        log.warning("llm_eval.live_side_degraded", eval_id=eval_id, source=live.source)
        raise EvalFailed("live side degraded")
    overrides = (Overrides(prompt_ids={draft.prompt_name: draft.id}, model_ids={})
                 if kind == "prompt"
                 else Overrides(prompt_ids={}, model_ids={draft.operation: draft.id}))
    try:
        draft_pin = await services.registry.pin_with_overrides(overrides)
    except Exception as exc:  # noqa: BLE001 -- a bad or unreadable draft fails the eval
        raise EvalFailed(f"the draft could not be pinned: {type(exc).__name__}: {exc}") from exc
    ev = _Eval(id=eval_id, kind=kind, operation=op, plan=plan, include_judge=include_judge,
               owner=owner, api_job_id=api_job_id, draft=draft, live=live,
               draft_pin=draft_pin, overrides=overrides)
    async with services.session_factory() as s:
        row = await s.get(LlmEvalRun, eval_id)
        assert row is not None
        row.versions = _versions(ev, services.code_revision, draft_fingerprint(kind, draft))
        await s.commit()
    return ev


def _side_versions(pin: PinnedVersions, op: Operation) -> dict[str, dict[str, int]]:
    model = pin.model(op)
    return {"prompts": {n: pin.prompts[n].version for n in prompts_of(op) if n in pin.prompts},
            "models": {op.value: model.version} if model is not None else {}}


def _versions(ev: _Eval, code_revision: str | None, fingerprint: str) -> dict[str, object]:
    """Both sides' prompt and model versions for the operation, the code
    revision and the draft's fingerprint. `live_versions` is live's, flat
    (`prompt:<name>`, `model:<operation>`): what Task 4.3's `is_stale`
    compares with live now."""
    live = _side_versions(ev.live, ev.operation)
    flat = {f"prompt:{n}": v for n, v in live["prompts"].items()}
    flat |= {f"model:{o}": v for o, v in live["models"].items()}
    return {"operation": ev.operation.value, "draft_kind": ev.kind,
            "draft_row_id": str(ev.draft.id), "draft_version": ev.draft.version,
            "live": live, "draft": _side_versions(ev.draft_pin, ev.operation),
            "live_versions": flat, "code_revision": code_revision,
            "draft_fingerprint": fingerprint}


# --- S1 --------------------------------------------------------------------


def _overrides_param(overrides: Overrides) -> dict[str, object]:
    return {"prompt_ids": dict(overrides.prompt_ids), "model_ids": dict(overrides.model_ids)}


async def _run_s1(services: EvalServices, ev: _Eval
                  ) -> tuple[_SideResult, _SideResult, dict[str, object]]:
    try:
        benchmark = load_benchmark(services.benchmark_dir)
    except (BenchmarkError, OSError, ValueError) as exc:
        raise EvalFailed(f"the benchmark cannot be read: {exc}") from exc
    by_id = {i.id: i for i in benchmark.items}
    ids = [str(i) for i in cast(list[object], ev.plan.get("items") or [])]
    gone = [i for i in ids if i not in by_id]
    if gone:
        raise EvalFailed(f"benchmark items no longer exist: {gone}")
    answers: dict[Side, list[EndpointAnswer]] = {"live": [], "draft": []}
    judged: dict[Side, list[ItemJudgement]] = {"live": [], "draft": []}
    trace_ids: dict[str, dict[str, str | None]] = {}
    run_ids: dict[str, dict[str, str]] = {}
    for item in (by_id[i] for i in ids):
        ev.check_lease()
        ev.check_deadline()
        pair = await _answer_pair(services, ev, item)
        trace_ids[item.id] = {side: pair[side][2] for side in SIDES}
        run_ids[item.id] = {side: pair[side][3] for side in SIDES}
        for side in SIDES:
            answer, evidence = pair[side][0], pair[side][1]
            answers[side].append(answer)
            if ev.include_judge and item.gold.required_claims:
                judged[side].append(await _judge(services, ev, item, answer, evidence))
    await _require_exercised(services, ev, LlmUsageEvent.agent_run_id.in_(
        [r["draft"] for r in run_ids.values()]))
    results = {side: _s1_side(score_run(Benchmark(benchmark.version, tuple(
        by_id[i] for i in ids)), answers[side])) for side in SIDES}
    extra: dict[str, object] = {"trace_ids": trace_ids, "runs": run_ids}
    if ev.include_judge:
        sub = Benchmark(benchmark.version, tuple(by_id[i] for i in ids))
        extra["judge"] = {side: _judge_json(summarise_judgements(sub, judged[side]))
                          for side in SIDES}
    return results["live"], results["draft"], extra


async def _require_exercised(services: EvalServices, ev: _Eval,
                             scope: ColumnElement[bool]) -> None:
    """R4 final review C1(b): an eval passes only if its draft side actually
    CALLED the draft -- at least one ledger row in `scope` for the
    operation, made with the draft prompt's name and version (a prompt
    draft) or the draft model config's version (a model draft). Items that
    never reach the operation would otherwise compare live with live and
    "pass". `scope` is the S1 draft side's runs, or (FOG) the eval's own
    job -- whose live-side rows carry live's versions, never the draft's."""
    e = LlmUsageEvent
    which = (and_(e.prompt_name == ev.draft.prompt_name, e.prompt_version == ev.draft.version)
             if ev.kind == "prompt" else e.model_config_version == ev.draft.version)
    async with services.session_factory() as s:
        hit = (await s.scalars(select(e.id).where(
            scope, e.operation == ev.operation.value, which).limit(1))).first()
        await s.rollback()
    if hit is None:
        raise EvalFailed(NEVER_EXERCISED)


def _s1_side(report: EvalReport) -> _SideResult:
    per_kind = {k: KindScores(s.accuracy, s.citation_validity, s.completion_rate)
                for k, s in report.by_kind.items()}
    items = {i.item_id: i.status == "correct" for i in report.items}
    detail: dict[str, object] = {
        "per_kind": {k: {"accuracy": v.accuracy, "citation_validity": v.citation_validity,
                         "completion_rate": v.completion_rate,
                         "run": report.by_kind[k].run, "correct": report.by_kind[k].correct,
                         "failed": report.by_kind[k].failed}
                     for k, v in per_kind.items()},
        "items": items,
        "reasons": {i.item_id: i.reason for i in report.items if i.reason},
    }
    return _SideResult(EvalSide(per_kind=per_kind, items=items), detail)


async def _existing_child(s: AsyncSession, ev: _Eval, side: Side, item_id: str
                         ) -> tuple[str, str, str | None] | None:
    """(run id, job id, trace id) of the child run an earlier delivery of
    this eval already submitted for (side, item), or None."""
    job = (await s.scalars(select(ApiJob).where(
        ApiJob.kind == LLM_EVAL_JOB, ApiJob.params["eval_id"].astext == ev.id,
        ApiJob.params["side"].astext == side, ApiJob.params["item_id"].astext == item_id,
    ).order_by(ApiJob.created_at).limit(1))).first()
    if job is None:
        return None
    run_id = (await s.scalars(select(AgentRunRow.id).where(
        AgentRunRow.api_job_id == job.id))).first()
    if run_id is None:
        return None
    trace_id = job.params.get("trace_id")
    return run_id, job.id, trace_id if isinstance(trace_id, str) else None


def _child_params(ev: _Eval, side: Side, item: BenchmarkItem) -> dict[str, object]:
    """What the child run is submitted with: what `/ask` submits (its
    validated body, `question` included), plus the draft's overrides on the
    draft side -- so both sides run exactly the path live traffic runs."""
    params: dict[str, object] = {"question": item.question}
    if side == "draft":
        params["llm_overrides"] = _overrides_param(ev.overrides)
    return params


async def _answer_pair(services: EvalServices, ev: _Eval, item: BenchmarkItem
                       ) -> dict[Side, tuple[EndpointAnswer, tuple[str, ...], str | None, str]]:
    """Both sides' answers to one item: (answer, cited evidence, trace id,
    run id) per side. Each side is its own trace root, its run's own child
    `llm_eval` job, owned by the eval's admin. A side an earlier delivery
    already submitted is reused, never submitted again."""
    submitted: dict[Side, tuple[str, str, str | None]] = {}
    outbox: list[str] = []
    async with services.session_factory() as s:
        for side in SIDES:
            existing = await _existing_child(s, ev, side, item.id)
            if existing is not None:
                log.info("llm_eval.item_reused", eval_id=ev.id, side=side, item=item.id)
                submitted[side] = existing
                ev.job_ids.append(existing[1])
                continue
            with tracing.span("llm_eval.item", {"fdi.eval_item": item.id,
                                                "fdi.draft": side == "draft"},
                              parent=tracing.root_context()) as span:
                trace_id, _ = tracing.span_ids(span)
                job_id = str(uuid.uuid4())
                await JobRepository(s).create(
                    job_id=job_id, user_id=ev.owner, kind=LLM_EVAL_JOB, correlation_id=ev.id,
                    params={"eval_id": ev.id, "parent_job_id": ev.api_job_id, "side": side,
                            "item_id": item.id, "trace_id": trace_id})
                try:
                    sub = await AgentRunService.submit(
                        s, services.supervisor, user_id=ev.owner, request=item.question,
                        params=_child_params(ev, side, item),
                        base_budget=services.base_budget, correlation_id=ev.id,
                        api_job_id=job_id, spend_cap=services.spend_cap)
                except DailySpendExceeded as exc:
                    raise EvalFailed(f"the admin's daily spend cap is reached: {exc}") from exc
                except RunRejected as exc:
                    raise EvalFailed(f"item {item.id} could not be submitted: {exc}") from exc
            ev.job_ids.append(job_id)
            submitted[side] = (sub.run_id, job_id, trace_id)
            outbox.append(sub.outbox_id)
        await s.commit()
    if services.publish is not None and outbox:
        await services.publish(outbox)
    await _wait(services, ev, item, [submitted[side][0] for side in SIDES])
    out: dict[Side, tuple[EndpointAnswer, tuple[str, ...], str | None, str]] = {}
    pins: dict[Side, object] = {}
    async with services.session_factory() as s:
        for side in SIDES:
            run_id, job_id, trace_id = submitted[side]
            run = await AgentRunRepository(s).get(run_id)
            job = await JobRepository(s).get(job_id)
            if run is None or job is None:
                raise EvalFailed(f"the {side} run of item {item.id} no longer exists")
            if run.stop_reason == StopReason.DAILY_SPEND_CAP.value:
                # A run the cap cut short answers partially: it could hide a
                # regression, so the eval has no verdict.
                raise EvalFailed(SPEND_CAP_REACHED)
            _check_pin(ev, side, run)
            pins[side] = run.versions
            answer, evidence = _answer(item, run, job.status, job.result, job.error)
            out[side] = (answer, evidence, trace_id, run_id)
        await s.rollback()
    _check_same_pins(ev, pins["live"], pins["draft"])
    return out


def _check_same_pins(ev: _Eval, live: object, draft: object) -> None:
    """R4 final review M2: one item's two runs pinned the same prompt and
    model versions everywhere except the draft's own key -- else live moved
    between their claims, and the two sides did not run the same system."""
    own = ("prompts", ev.draft.prompt_name) if ev.kind == "prompt" \
        else ("models", ev.draft.operation)
    if not isinstance(live, Mapping) or not isinstance(draft, Mapping):
        raise EvalFailed(LIVE_MOVED)
    for key in ("prompts", "models"):
        lv, dv = live.get(key), draft.get(key)
        if not isinstance(lv, Mapping) or not isinstance(dv, Mapping):
            raise EvalFailed(LIVE_MOVED)
        left = {k: v for k, v in lv.items() if (key, k) != own}
        right = {k: v for k, v in dv.items() if (key, k) != own}
        if left != right:
            raise EvalFailed(LIVE_MOVED)


def _check_pin(ev: _Eval, side: Side, run: AgentRunRow) -> None:
    """The child pinned what its side is, or the eval fails (closed: a pin
    the run did not record counts as wrong):

    * live -- from the registry itself (`source` "registry"; anything else,
      or none, is degraded), at exactly the versions the eval recorded for
      the operation (else live moved during the eval);
    * the draft -- at the draft's version."""
    versions = run.versions
    if not isinstance(versions, Mapping):
        raise EvalFailed(f"the {side} side's run {run.id} recorded no pinned versions")
    if side == "live":
        if versions.get("source") != "registry":
            raise EvalFailed("live side degraded")
        recorded = _side_versions(ev.live, ev.operation)
        for key in ("prompts", "models"):
            pinned = versions.get(key)
            for name, version in recorded[key].items():
                if not isinstance(pinned, Mapping) or pinned.get(name) != version:
                    raise EvalFailed(LIVE_MOVED)
        return
    key = "prompts" if ev.kind == "prompt" else "models"
    name = ev.draft.prompt_name if ev.kind == "prompt" else ev.draft.operation
    pinned = versions.get(key)
    if not isinstance(pinned, Mapping) or pinned.get(name) != ev.draft.version:
        got = pinned.get(name) if isinstance(pinned, Mapping) else None
        raise EvalFailed(f"the draft side's run {run.id} did not run the draft "
                         f"({key} {name} v{got})")


def _answer(item: BenchmarkItem, run: AgentRunRow, job_status: str, result: object,
            error: str | None) -> tuple[EndpointAnswer, tuple[str, ...]]:
    if job_status == "succeeded" and isinstance(result, Mapping):
        answer, evidence = answer_from_ask_result(item.id, result)
        if answer is not None:
            return answer, evidence
        return EndpointAnswer(item_id=item.id, answer=None,
                              error=f"run {run.id} result carries no answer text"), ()
    return EndpointAnswer(item_id=item.id, answer=None,
                          error=f"run {run.id} {run.status}: {run.error or error}"), ()


async def _wait(services: EvalServices, ev: _Eval, item: BenchmarkItem,
                run_ids: Sequence[str]) -> None:
    """Poll until every run is finished. A run parked on an Approval counts
    as finished (nobody approves an eval's tool call; it is cancelled and
    scored as failed). After `child_timeout_seconds` the unfinished runs are
    cancelled and the eval fails."""
    deadline = time.monotonic() + services.child_timeout_seconds
    done = {s.value for s in TERMINAL_RUN_STATUSES}
    while True:
        async with services.session_factory() as s:
            repo = AgentRunRepository(s)
            rows = {i: await repo.get(i) for i in run_ids}
            statuses = {i: r.status for i, r in rows.items() if r is not None}
            await s.rollback()
        gone = [i for i in run_ids if i not in statuses]
        if gone:
            raise EvalFailed(f"the run(s) {gone} of item {item.id} no longer exist")
        # Another worker holds the job: stop before touching anything (M1).
        ev.check_lease()
        if all(st in done for st in statuses.values()):
            return
        parked = [r for r, st in statuses.items() if st == RunStatus.AWAITING_APPROVAL.value]
        if parked:
            await _cancel(services, ev, parked)
        unfinished = [r for r, st in statuses.items() if st not in done]
        if time.monotonic() >= deadline:
            await _cancel(services, ev, unfinished)
            raise EvalFailed(f"timed out after {services.child_timeout_seconds:g}s waiting "
                             f"for the runs of item {item.id}")
        try:
            ev.check_deadline()
        except EvalFailed:
            await _cancel(services, ev, unfinished)
            raise
        await asyncio.sleep(services.poll_interval)


async def _cancel(services: EvalServices, ev: _Eval, run_ids: Sequence[str]) -> None:
    for run_id in run_ids:
        try:
            async with services.session_factory() as s:
                await AgentRunService.cancel(s, run_id, ev.owner)
                await s.commit()
        except Exception as exc:  # noqa: BLE001 -- best effort; the eval fails anyway
            log.warning("llm_eval.cancel_failed", eval_id=ev.id, run_id=run_id,
                        error=repr(exc))


async def _judge(services: EvalServices, ev: _Eval, item: BenchmarkItem,
                 answer: EndpointAnswer, evidence: Sequence[str]) -> ItemJudgement:
    """One judge call on the PINNED `eval_judge` prompt and `eval.judge`
    model (live's; no eval ever overrides them -- the judge is review-only).
    Shown, never gating. A failure is a judge error, never an exception."""
    client = services.judge_client
    if client is None:
        return judge_error(item, "the judge is not configured: missing agent client")
    if answer.error is not None or answer.answer is None:
        return not_judged(item, answer.error or "no answer returned")
    prompt = ev.live.prompt_or(JUDGE_PROMPT)
    meta = prompt.meta(Operation.EVAL_JUDGE, model=ev.live.model(Operation.EVAL_JUDGE))
    messages = judge_messages(item, answer.answer, evidence)
    messages[0] = {"role": "system", "content": prompt.text}
    try:
        response = await asyncio.to_thread(client.complete, messages, [], meta=meta)
    except Exception as exc:  # noqa: BLE001 -- any judge failure is a judge error
        return judge_error(item, f"judge call failed: {type(exc).__name__}: {exc}")
    if response.usage is not None:
        async with services.session_factory() as s:
            await RegistryRepository(s).record_llm_call(
                str(uuid.uuid4()), usage=response.usage, meta=meta, source=JUDGE_SOURCE,
                correlation_id=ev.id, api_job_id=ev.api_job_id, user_id=ev.owner)
            await s.commit()
    return parse_judgement(item, response.content or "")


def _judge_json(report: JudgeReport) -> dict[str, object]:
    o = report.overall
    return {"items": o.items, "judge_errors": o.judge_errors, "claims": o.claims,
            "supported_claims": o.supported_claims, "fully_supported": o.fully_supported,
            "claim_support_rate": o.claim_support_rate,
            "full_support_rate": o.full_support_rate}


# --- FOG -------------------------------------------------------------------


def _groundtruth(directory: Path) -> list[GroundTruth]:
    out = []
    for path in sorted(directory.glob("*.json")):
        gt = parse_groundtruth(json.loads(path.read_text(encoding="utf-8")))
        if gt is not None:
            out.append(gt)
    return out


async def _run_fog(services: EvalServices, ev: _Eval
                   ) -> tuple[_SideResult, _SideResult, dict[str, object]]:
    if services.extractor is None:
        raise EvalFailed("the FOG-mapping eval needs the extractor client (FDI_GPT_*)")
    schema = services.schema
    if schema is None:
        schema, _source = await load_schema(store=services.store,
                                            seed_path=services.extraction_schema_path)
    truths = _groundtruth(groundtruth_dir(services.benchmark_dir))
    # The mapping calls are the admin's spend, as the S1 runs are: refused
    # up front once their daily cap is spent (the S1 runs are admitted at
    # submit, by AgentRunService).
    async with services.session_factory() as s:
        try:
            await admit_spend(s, ev.owner, services.spend_cap)
        except DailySpendExceeded as exc:
            raise EvalFailed(f"the admin's daily spend cap is reached: {exc}") from exc
        finally:
            await s.rollback()
    per_kind: dict[Side, dict[str, KindScores]] = {"live": {}, "draft": {}}
    items: dict[Side, dict[str, bool]] = {"live": {}, "draft": {}}
    keys: dict[Side, dict[str, str]] = {"live": {}, "draft": {}}
    trace_ids: dict[str, dict[str, str | None]] = {}
    for issuer in (str(i) for i in cast(list[object], ev.plan.get("items") or [])):
        ev.check_lease()
        ev.check_deadline()
        gts = [g for g in truths if g.issuer == issuer]
        if not gts:
            raise EvalFailed(f"no ground truth for {issuer}")
        doc_id, fog, fog_hash = await _fog_objects(services, issuer)
        trace_ids[issuer] = {}
        for side, pin in (("live", ev.live), ("draft", ev.draft_pin)):
            side = cast(Side, side)
            body, key, trace_id = await _map(services, ev, side, pin, doc_id, fog, fog_hash,
                                             schema)
            keys[side][issuer], trace_ids[issuer][side] = key, trace_id
            matched = _score_fog(issuer, gts, fog, body)
            items[side].update(matched)
            hits = sum(matched.values())
            per_kind[side][issuer] = KindScores(hits / len(matched) if matched else 0.0,
                                                1.0, 1.0)
    results = {}
    for side in SIDES:
        detail: dict[str, object] = {
            "per_kind": {k: {"accuracy": v.accuracy, "citation_validity": 1.0,
                             "completion_rate": 1.0} for k, v in per_kind[side].items()},
            "items": items[side], "artifact_keys": keys[side]}
        results[side] = _SideResult(EvalSide(per_kind[side], items[side]), detail)
    # C1(b) for FOG: a pin carrying the draft proves nothing -- the stage
    # body calls the model only for rows the free tiers (memory, lexical)
    # leave, and not at all when none are left or no candidate is. So, as
    # for S1, the ledger must show a call the draft side made with the
    # draft: rows of this eval's job (`_flush_usage`), at the draft's
    # version.
    if ev.api_job_id is None:
        raise EvalFailed(NEVER_EXERCISED)
    await _require_exercised(services, ev, LlmUsageEvent.api_job_id == ev.api_job_id)
    return results["live"], results["draft"], {"trace_ids": trace_ids}


async def _fog_objects(services: EvalServices, issuer: str
                       ) -> tuple[str, Mapping[str, object], str]:
    """(doc id, its `fog_objects` body, that body's output hash) for the
    latest version of the issuer's Report -- read only."""
    doc_key = services.fog_reports.get(issuer)
    if doc_key is None:
        raise EvalFailed(f"no Report is named for ground-truth issuer {issuer}")
    async with services.session_factory() as s:
        versions = await DocumentRepository(s).list_by_doc_key(doc_key)
        if not versions:
            raise EvalFailed(f"the {issuer} Report ({doc_key}) is not in FDI")
        doc_id = versions[-1].id
        run = await RegistryRepository(s).latest_completed_run(doc_id, "fog_objects")
        key, output_hash = (run.artifact_key, run.output_hash) if run else (None, None)
        await s.rollback()
    if key is None:
        raise EvalFailed(f"the {issuer} Report ({doc_key}) has no fog_objects artifact")
    fog = await services.store.get_json(key)
    if not isinstance(fog, Mapping):
        raise EvalFailed(f"the {issuer} fog_objects artifact is not an object")
    return doc_id, fog, output_hash or ""


async def _map(services: EvalServices, ev: _Eval, side: Side, pin: PinnedVersions,
               doc_id: str, fog: Mapping[str, object], fog_hash: str,
               schema: Mapping[str, object]) -> tuple[Mapping[str, object], str, str | None]:
    """The `fog_mapping` stage body on `pin`, stored under an eval-only key
    (`eval/<eval id>/<side>/artifacts/...`); its calls billed to the ledger
    as `eval_fog_mapping`, owned by the eval's admin, with no stage run."""
    # Imported here: importing the module registers the stage in the global
    # REGISTRY, which merely importing `jobs` must not do.
    from fdi.modules.facts import FogMappingStage

    stage = FogMappingStage()
    usage = UsageAccumulator()
    svcs: dict[str, object] = {"schema": schema, "extractor": services.extractor,
                               "usage": usage, "llm_pinned": pin}

    async def read(d: str, upstream: str) -> object:
        if d == doc_id and upstream == "fog_objects":
            return fog
        raise ValueError(f"the FOG-mapping eval reads only {doc_id}'s fog_objects")

    with tracing.bind(correlation_id=ev.id, doc_id=doc_id), tracing.span(
            "llm_eval.item", {"fdi.eval_item": doc_id, "fdi.draft": side == "draft",
                              "fdi.stage": FOG_STAGE},
            parent=tracing.root_context()) as span:
        trace_id, _ = tracing.span_ids(span)
        try:
            body = await stage.run(StageContext(doc_id=doc_id, read_artifact=read,
                                                services=MappingProxyType(svcs)))
        finally:
            await _flush_usage(services, ev, usage, doc_id)
    material = stage.key_material(svcs)
    input_hash = derived_input_hash([fog_hash, material]) if material \
        else derived_input_hash([fog_hash])
    key = (f"{EVAL_KEY_PREFIX}{ev.id}/{side}/"
           + artifact_key(doc_id, FOG_STAGE, stage.version, input_hash))
    await services.store.put_json(key, body)
    if not isinstance(body, Mapping):
        raise EvalFailed(f"fog_mapping returned {type(body).__name__}, not an object")
    return body, key, trace_id


async def _flush_usage(services: EvalServices, ev: _Eval, usage: UsageAccumulator,
                       doc_id: str) -> None:
    if not usage.llm_calls:
        return
    async with services.session_factory() as s:
        repo = RegistryRepository(s)
        for call in usage.llm_calls:
            await repo.record_llm_call(
                str(uuid.uuid4()), usage=call.usage, meta=call.meta,
                source=f"{EVAL_SOURCE_PREFIX}{call.source}", doc_id=doc_id,
                correlation_id=ev.id, api_job_id=ev.api_job_id, user_id=ev.owner,
                error_kind=call.error_kind)
        await s.commit()


def _score_fog(issuer: str, gts: Sequence[GroundTruth], fog: Mapping[str, object],
               mapping: Mapping[str, object]) -> dict[str, bool]:
    """Ground-truth value id (`<issuer>:<basis>:<statement>:<tag>`) -> matched,
    for one side's mapping: the Report's line items (values) joined with the
    mapping's MAPS_TO edges, scored one value at a time by `score_document`."""
    out: dict[str, bool] = {}
    for gt in gts:
        produced = facts_from_fog(_merged(fog, mapping, gt.basis), basis=gt.basis)
        for tag, value in gt.values.items():
            one = GroundTruth(issuer=gt.issuer, fiscal_year=gt.fiscal_year, basis=gt.basis,
                              statement=gt.statement, values={tag: value}, not_reported=())
            out[f"{issuer}:{gt.basis}:{gt.statement}:{tag}"] = \
                score_document(one, produced).correct == 1
    return out


def _region(body: Mapping[str, object], basis: str) -> Mapping[str, object]:
    bases = body.get("bases")
    region = bases.get(basis) if isinstance(bases, Mapping) else None
    return region if isinstance(region, Mapping) else {}


def _merged(fog: Mapping[str, object], mapping: Mapping[str, object],
            basis: str) -> dict[str, object]:
    return {"bases": {basis: {"line_items": _region(fog, basis).get("line_items") or [],
                              "edges": _region(mapping, basis).get("edges") or []}}}


# --- finishing -------------------------------------------------------------


async def _cost_inr(services: EvalServices, eval_id: str, api_job_id: str | None) -> Decimal:
    """What the eval billed: every ledger row of its job and of every child
    job any delivery of it made."""
    e = LlmUsageEvent
    async with services.session_factory() as s:
        ids = list((await s.scalars(select(ApiJob.id).where(
            ApiJob.kind == LLM_EVAL_JOB, ApiJob.params["eval_id"].astext == eval_id))).all())
        ids += [api_job_id] if api_job_id else []
        usd = (await s.execute(select(func.coalesce(
            func.sum(usage_cost_usd(e, services.prices)), 0)).where(
                e.api_job_id.in_(ids)))).scalar_one() if ids else 0
        await s.rollback()
    return (Decimal(usd) * Decimal(str(services.usd_to_inr))).quantize(Decimal("0.0001"))


async def _finish(services: EvalServices, ev: _Eval, *, verdict: Verdict,
                  live: _SideResult, draft: _SideResult, extra: Mapping[str, object]) -> None:
    status = "passed" if verdict.passed else "failed"
    verdict_json = {"passed": verdict.passed, "drops": verdict.drops,
                    "regressed_items": verdict.regressed_items}
    scores: dict[str, object] = {"live": live.detail, "draft": draft.detail, **extra}
    # The cost query and the report upload run BEFORE the row lock (Task
    # 5.0): a FOR UPDATE held across them would block `reap_abandoned` for
    # as long as the store takes.
    cost = await _cost_inr(services, ev.id, ev.api_job_id)
    async with services.session_factory() as s:
        row = await s.get(LlmEvalRun, ev.id)
        if row is None or row.status != "running":
            _finish_skipped(ev.id, row)
            await s.rollback()
            return
        report = render_report(row, verdict_json, scores, cost)
        await s.rollback()
    key = f"{EVAL_KEY_PREFIX}{ev.id}/report.md"
    await services.store.put_bytes(key, report.encode("utf-8"), "text/markdown")
    async with services.session_factory() as s:
        row = (await s.scalars(select(LlmEvalRun).where(LlmEvalRun.id == ev.id)
                               .with_for_update())).first()
        if row is None or row.status != "running":
            _finish_skipped(ev.id, row)
            await s.rollback()
            return
        row.status, row.verdict, row.scores = status, verdict_json, scores
        row.report_key, row.cost_inr = key, cost
        row.error, row.finished_at = None, datetime.now(UTC)
        _audit_finished(s, row, f"{status}: {len(verdict.drops)} drop(s), "
                                f"{len(verdict.regressed_items)} regressed item(s)")
        await s.commit()
    log.info("llm_eval.finished", eval_id=ev.id, status=status, drops=len(verdict.drops),
             regressed=len(verdict.regressed_items))


def _finish_skipped(eval_id: str, row: LlmEvalRun | None) -> None:
    # Finished (or failed, or reaped) by another delivery meanwhile: its
    # outcome stands.
    log.warning("llm_eval.finish_skipped", eval_id=eval_id,
                status=row.status if row else None)


async def _fail(services: EvalServices, eval_id: str, error: str, *,
                lease: LeaseKeeper | None = None) -> None:
    """Record a failure without a verdict, with what the eval billed so far.
    Only while the row is `running` and the job's lease is still ours (a
    worker that lost it must not overwrite the delivery that holds it). Best
    effort: bookkeeping must never mask the cause."""
    log.warning("llm_eval.failed", eval_id=eval_id, error=error)
    if lease is not None and lease.lost:
        log.warning("llm_eval.fail_skipped_lease_lost", eval_id=eval_id)
        return
    try:
        async with services.session_factory() as s:
            row = await s.get(LlmEvalRun, eval_id)
            if row is None or row.status != "running":
                await s.rollback()
                return
            api_job_id = row.api_job_id
            await s.rollback()
        # Priced before the row lock, not under it (Task 5.0).
        cost = await _cost_inr(services, eval_id, api_job_id)
        async with services.session_factory() as s:
            row = (await s.scalars(select(LlmEvalRun).where(LlmEvalRun.id == eval_id)
                                   .with_for_update())).first()
            if row is None or row.status != "running":
                await s.rollback()
                return
            row.status, row.verdict, row.error = "failed", None, error[:2_000]
            row.cost_inr, row.finished_at = cost, datetime.now(UTC)
            _audit_finished(s, row, f"failed without a verdict: {error}")
            await s.commit()
    except Exception as exc:  # noqa: BLE001 -- must not mask the cause
        log.error("llm_eval.mark_failed_failed", eval_id=eval_id, error=repr(exc))


def _audit_finished(session: AsyncSession, row: LlmEvalRun, outcome: str) -> None:
    record_audit(
        session, action=EVAL_FINISHED, path=AuditPath.REGISTRY,
        subject_type=PROMPT_SUBJECT if row.kind == "prompt" else MODEL_SUBJECT,
        subject_id=row.draft_row_id, user_id=row.created_by, actor_kind=ActorKind.SYSTEM,
        summary=f"The {row.operation} eval of a {row.kind} draft {outcome}",
        details={"eval_run_id": row.id, "operation": row.operation, "status": row.status,
                 "error": row.error},
    )


def render_report(row: LlmEvalRun, verdict: Mapping[str, Any], scores: Mapping[str, Any],
                  cost_inr: Decimal) -> str:
    """The eval's Markdown report: the verdict, the versions both sides ran,
    per-kind scores side by side, every item that differs, and the judge's
    scores when it ran (shown, never gating)."""
    versions = row.versions or {}
    planned = row.plan.get("items")
    n_items = len(planned) if isinstance(planned, list) else 0
    lines = [
        f"# Eval {row.id}: {'PASSED' if verdict['passed'] else 'FAILED'}",
        "",
        f"- Operation: `{row.operation}`; draft: {row.kind} `{row.draft_row_id}`",
        f"- Eval: {row.plan.get('kind')} over {n_items} item(s); "
        f"code revision `{versions.get('code_revision')}`",
        f"- Live versions: `{json.dumps(versions.get('live'))}`",
        f"- Draft versions: `{json.dumps(versions.get('draft'))}`",
        f"- Cost: INR {cost_inr} (estimated INR {row.estimate_inr})",
        "",
        "## Verdict (strict no-drop)",
        "",
    ]
    drops = verdict.get("drops") or []
    regressed = verdict.get("regressed_items") or []
    lines += [f"- drop: {d}" for d in drops] or ["- no metric dropped"]
    lines += [f"- regressed: `{i}`" for i in regressed] or ["- no item regressed"]
    lines += ["", "## Scores", "", "| kind | metric | live | draft |", "|---|---|---|---|"]
    live, draft = scores["live"]["per_kind"], scores["draft"]["per_kind"]
    for kind in sorted(set(live) | set(draft)):
        for metric in ("accuracy", "citation_validity", "completion_rate"):
            lv = live.get(kind, {}).get(metric)
            dv = draft.get(kind, {}).get(metric)
            lines.append(f"| {kind} | {metric} | {_cell(lv)} | {_cell(dv)} |")
    lines += ["", "## Items that differ", ""]
    li, di = scores["live"]["items"], scores["draft"]["items"]
    differ = sorted(i for i in set(li) | set(di) if li.get(i) != di.get(i))
    lines += [f"- `{i}`: live {'ok' if li.get(i) else 'miss'}, "
              f"draft {'ok' if di.get(i) else 'miss'}" for i in differ] or ["- none"]
    if "judge" in scores:
        lines += ["", "## LLM judge (shown only; never gates)", "",
                  f"- live: `{json.dumps(scores['judge']['live'])}`",
                  f"- draft: `{json.dumps(scores['judge']['draft'])}`"]
    return "\n".join(lines) + "\n"


def _cell(value: object) -> str:
    return f"{value:.4f}" if isinstance(value, float) else "-"


# --------------------------------------------------------------------------
# The `llm_eval` API job (registry R4; R3.2: registered with the generic job
# runner).
# --------------------------------------------------------------------------


class LlmEvalJobServices(Protocol):
    """The slice of a job's services an `llm_eval` job reads."""

    @property
    def session_factory(self) -> async_sessionmaker[AsyncSession]: ...
    # What an `llm_eval` job runs with; None fails such a job.
    @property
    def llm_eval(self) -> EvalServices | None: ...


async def _llm_eval(params: dict[str, object], services: LlmEvalJobServices,
                    ref: JobRef) -> object:
    """An eval of a registry draft (registry R4, `fdi.modules.evaluation.services.llm_eval`).
    The eval's outcome -- passed, a regression, or no verdict -- is on its
    `llm_eval_run` row; the job succeeds once that is recorded. A child job
    (one side of one S1 item) is finished by its Agent run, never here."""
    if "side" in params:  # a child job: {eval_id, parent_job_id, side, item_id}
        raise JobRejected("an llm_eval child job is executed by its Agent run")
    if services.llm_eval is None:
        raise JobRejected("llm_eval is not configured on this worker")
    eval_id = str(params["eval_id"])
    await run_eval(eval_id, services.llm_eval, lease=ref.lease)
    async with services.session_factory() as s:
        row = await s.get(LlmEvalRun, eval_id)
        status, error = (row.status, row.error) if row is not None else (None, None)
        await s.rollback()
    return {"eval_id": eval_id, "status": status, "error": error}


def register_job_handlers(registry: JobHandlerRegistry) -> None:
    registry.register("llm_eval", _llm_eval)
