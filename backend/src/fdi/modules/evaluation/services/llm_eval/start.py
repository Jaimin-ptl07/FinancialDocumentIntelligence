"""Starting an eval: the plan, the estimate and `start_eval` (see the
package docstring)."""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.modules.agents.domain.runtime import RunStatus
from fdi.modules.agents.models import AgentRunRow
from fdi.modules.audit import record_audit
from fdi.modules.audit.domain.events import ActorKind, AuditPath
from fdi.modules.documents import RegistryRepository
from fdi.modules.evaluation.domain.benchmark import (
    Benchmark,
    BenchmarkError,
    combine_benchmarks,
)
from fdi.modules.evaluation.services.llm_eval.common import (
    EVAL_START_LOCK,
    EVAL_STARTED,
    FOG_STAGE,
    JUDGE_SOURCE,
    RECENT,
    EvalKind,
    EvalRejected,
    EvalStarted,
    RecentCosts,
    log,
)
from fdi.modules.evaluation.services.llm_eval.finish import _audit_finished
from fdi.modules.identity import is_admin
from fdi.modules.jobs import (
    TOPIC_API_JOB,
    JobRepository,
    OutboxRepository,
    api_job_message,
)
from fdi.modules.llmops import (
    ABANDONED,
    MODEL_SUBJECT,
    PROMPT_SUBJECT,
    LlmEvalRunRepository,
    LlmRegistryRepository,
    NotAdmin,
    operation_for,
)
from fdi.modules.llmops.domain.gate import (
    EVAL_FOR,
    LLM_EVAL_JOB,
    EvalPlan,
)
from fdi.modules.research import SUPERVISOR_GRAPH
from fdi.modules.usage import (
    SpendCap,
    UsagePrices,
    spend_today,
    usage_cost_usd,
)
from fdi.modules.usage.models import LlmUsageEvent
from fdi.platform.config import Settings, get_settings
from fdi.shared.llm.call import Operation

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
    if not await is_admin(session, user_id):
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
    in_flight = await LlmEvalRunRepository(session).first_unfinished_id()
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
    run = await LlmEvalRunRepository(session).add(
        id=eval_id, kind=kind, draft_row_id=row.id, operation=op.value, plan=plan,
        status="queued", include_judge=include_judge,
        estimate_inr=Decimal(str(round(estimate, 4))), api_job_id=job_id, created_by=user_id)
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
    repo = LlmEvalRunRepository(session)
    rows = await repo.lock_past_deadline()
    for row in rows:
        repo.mark_abandoned(row, finished_at=datetime.now(UTC))
        _audit_finished(session, row, f"failed without a verdict: {ABANDONED}")
        log.warning("llm_eval.abandoned", eval_id=row.id, created_at=str(row.created_at))
    if rows:
        await session.flush()
    return [r.id for r in rows]
