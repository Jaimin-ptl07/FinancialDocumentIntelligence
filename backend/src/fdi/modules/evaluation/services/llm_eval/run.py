"""Running an eval: the job body (`run_eval`)."""

from __future__ import annotations

from datetime import timedelta
from typing import cast

from fdi.modules.evaluation.services.llm_eval.common import (
    EvalFailed,
    EvalKind,
    EvalServices,
    _LeaseGone,
    log,
)
from fdi.modules.evaluation.services.llm_eval.finish import _fail, _finish
from fdi.modules.evaluation.services.llm_eval.fog import _run_fog
from fdi.modules.evaluation.services.llm_eval.prepare import _prepare
from fdi.modules.evaluation.services.llm_eval.s1 import _run_s1
from fdi.modules.jobs import LeaseKeeper
from fdi.modules.llmops import EVAL_DEADLINE_SECONDS, LlmEvalRunRepository
from fdi.modules.llmops.domain.gate import regression
from fdi.shared.llm.call import Operation

# --------------------------------------------------------------------------
# Running an eval
# --------------------------------------------------------------------------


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
        repo = LlmEvalRunRepository(s)
        row = await repo.get(eval_id)
        if row is None:
            raise LookupError(f"llm_eval_run {eval_id} not found")
        if row.status in ("passed", "failed"):
            log.info("llm_eval.already_finished", eval_id=eval_id, status=row.status)
            return
        repo.mark_running(row)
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
