"""Finishing an eval: its cost, verdict, failure and report."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.modules.audit import record_audit
from fdi.modules.audit.domain.events import ActorKind, AuditPath
from fdi.modules.evaluation.services.llm_eval.common import (
    EVAL_FINISHED,
    EVAL_KEY_PREFIX,
    EvalServices,
    _Eval,
    _SideResult,
    log,
)
from fdi.modules.jobs import LeaseKeeper
from fdi.modules.jobs.models import ApiJob
from fdi.modules.llmops import (
    MODEL_SUBJECT,
    PROMPT_SUBJECT,
    LlmEvalRunRepository,
)
from fdi.modules.llmops.domain.gate import (
    LLM_EVAL_JOB,
    Verdict,
)
from fdi.modules.llmops.models import LlmEvalRun
from fdi.modules.usage import usage_cost_usd
from fdi.modules.usage.models import LlmUsageEvent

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
        row = await LlmEvalRunRepository(s).get(ev.id)
        if row is None or row.status != "running":
            _finish_skipped(ev.id, row)
            await s.rollback()
            return
        report = render_report(row, verdict_json, scores, cost)
        await s.rollback()
    key = f"{EVAL_KEY_PREFIX}{ev.id}/report.md"
    await services.store.put_bytes(key, report.encode("utf-8"), "text/markdown")
    async with services.session_factory() as s:
        repo = LlmEvalRunRepository(s)
        row = await repo.get_for_update(ev.id)
        if row is None or row.status != "running":
            _finish_skipped(ev.id, row)
            await s.rollback()
            return
        repo.mark_finished(row, status=status, verdict=verdict_json, scores=scores,
                           report_key=key, cost_inr=cost, finished_at=datetime.now(UTC))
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
            row = await LlmEvalRunRepository(s).get(eval_id)
            if row is None or row.status != "running":
                await s.rollback()
                return
            api_job_id = row.api_job_id
            await s.rollback()
        # Priced before the row lock, not under it (Task 5.0).
        cost = await _cost_inr(services, eval_id, api_job_id)
        async with services.session_factory() as s:
            repo = LlmEvalRunRepository(s)
            row = await repo.get_for_update(eval_id)
            if row is None or row.status != "running":
                await s.rollback()
                return
            repo.mark_failed(row, error=error[:2_000], cost_inr=cost,
                             finished_at=datetime.now(UTC))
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
