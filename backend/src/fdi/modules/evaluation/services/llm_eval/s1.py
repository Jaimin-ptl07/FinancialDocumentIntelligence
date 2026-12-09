"""The S1 eval: both sides of every benchmark item, as `/ask` runs."""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Mapping, Sequence
from typing import cast

from sqlalchemy import ColumnElement, and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.modules.agents import (
    AgentRunRepository,
    AgentRunService,
    RunRejected,
)
from fdi.modules.agents.domain.runtime import TERMINAL_RUN_STATUSES, RunStatus, StopReason
from fdi.modules.agents.models import AgentRunRow
from fdi.modules.documents import RegistryRepository
from fdi.modules.evaluation.domain.answer_scoring import EndpointAnswer, EvalReport, score_run
from fdi.modules.evaluation.domain.ask_result import answer_from_ask_result
from fdi.modules.evaluation.domain.benchmark import (
    Benchmark,
    BenchmarkError,
    BenchmarkItem,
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
from fdi.modules.evaluation.services.llm_eval.common import (
    JUDGE_SOURCE,
    LIVE_MOVED,
    NEVER_EXERCISED,
    SIDES,
    SPEND_CAP_REACHED,
    EvalFailed,
    EvalServices,
    Side,
    _Eval,
    _SideResult,
    log,
)
from fdi.modules.evaluation.services.llm_eval.prepare import _side_versions
from fdi.modules.evaluation.services.llm_eval.start import load_benchmark
from fdi.modules.jobs import JobRepository
from fdi.modules.jobs.models import ApiJob
from fdi.modules.llmops import Overrides
from fdi.modules.llmops.domain.gate import (
    LLM_EVAL_JOB,
    EvalSide,
    KindScores,
)
from fdi.modules.usage import DailySpendExceeded
from fdi.modules.usage.models import LlmUsageEvent
from fdi.observability import tracing
from fdi.shared.llm.call import Operation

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
