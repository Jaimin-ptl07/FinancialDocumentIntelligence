"""Operating the agent system (S10 #39): alerts, activity retention, and the
spend views an operator reads (design §13.5, §16.2).

**Alerts** (`check_alerts`): the four conditions an operator must hear about
before Invitees do --

* `stuck_run`: an Agent run `running` with no Run event for
  `FDI_ALERT_STUCK_RUN_HEARTBEATS` leases (a live worker always says
  something; the stale-lease sweep handles a dead one, this catches one that
  is alive but wedged);
* `outbox_backlog`: unsent outbox rows above a count, or the oldest older
  than an age (the broker or the relay is down);
* `agent_error_rate`: the share of Agent runs that FAILED in the window, once
  enough have finished to mean anything;
* `daily_spend`: today's total model spend above an operator threshold.

And four on model calls and run quality (LLM observability O1, spec §8), over
the same window as the error rate, read from the usage ledger and the runs --
no tracing backend needed:

* `llm_failure_rate`: model calls the policy gave up on (`status='failed'`
  ledger rows) over all calls, once enough calls were made;
* `llm_retry_rate`: calls that needed more than one request;
* `zero_tool_research`: finished supervisor runs with a research task that
  made no tool call -- an answer the model wrote without looking anything up
  (the "0 tasks" failure);
* `policy_replaced_rate`: answered runs whose prose the answer policy had to
  replace (the model wrote figures it could not back).

`AlertSink` sends each to Sentry as a warning event (one fingerprint per
kind, so repeats group) and logs it, with a cooldown per kind so a condition
that lasts an hour is one alert, not one per relay tick. The outbox relay
runs the checks on its own cadence; `fdi-agent health` runs them once and
exits non-zero when any fires (for cron or a deploy check).

**Activity retention** (`summarise_activity`): a run's events and tool audit
are kept `FDI_AGENT_ACTIVITY_RETENTION_DAYS` (180) after it ends, then
summarised onto the run (`activity_summary`: event counts by type, tool calls
by tool and status, failures, first and last event) and deleted. Only runs
whose checkpoints are already purged qualify -- a run that can still be
resumed keeps the tool audit its resume depends on.

**Spend** (`spend_report`): model spend per day, per Invitee, and per
completed Agent task, priced at read time like the costing views.
"""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Final

import structlog
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from fdi.modules.agents.domain.runtime import RunStatus
from fdi.modules.jobs.models import OutboxEventRow
from fdi.modules.llmops.models import PromptVersionRow
from fdi.modules.usage import SpendCap, cost_usd_expr
from fdi.modules.usage.models import LlmUsageEvent
from fdi.platform.config import Settings
from fdi.platform.db.models import AgentEventRow, AgentRunRow, AgentTaskRow, AgentToolInvocationRow

log = structlog.get_logger(__name__)

STUCK_RUN: Final = "stuck_run"
OUTBOX_BACKLOG: Final = "outbox_backlog"
ERROR_RATE: Final = "agent_error_rate"
DAILY_SPEND: Final = "daily_spend"
LLM_FAILURE_RATE: Final = "llm_failure_rate"
LLM_RETRY_RATE: Final = "llm_retry_rate"
ZERO_TOOL_RESEARCH: Final = "zero_tool_research"
POLICY_REPLACED_RATE: Final = "policy_replaced_rate"
LLM_REGISTRY_CODE_DRAFTS: Final = "llm_registry_code_drafts"
# Graph and specialist names, as the runtime stores them (fdi.pipeline.supervisor);
# literals here so operating the system does not import the agents.
_SUPERVISOR_GRAPH: Final = "supervisor"
_RESEARCH: Final = "research"

_FINISHED: Final = (RunStatus.COMPLETED.value, RunStatus.COMPLETED_PARTIAL.value,
                    RunStatus.FAILED.value)
_TERMINAL: Final = (*_FINISHED, RunStatus.CANCELLED.value)


@dataclass(frozen=True)
class AlertThresholds:
    lease_seconds: int = 120
    stuck_run_heartbeats: int = 3
    outbox_backlog: int = 100
    outbox_age_seconds: int = 300
    error_rate: float = 0.25
    error_rate_min_runs: int = 8
    error_window_minutes: int = 60
    daily_spend_inr: float = 5_000.0
    llm_failure_rate: float = 0.10
    llm_retry_rate: float = 0.25
    llm_min_calls: int = 20
    zero_tool_research_rate: float = 0.20
    zero_tool_research_min_runs: int = 5
    policy_replaced_rate: float = 0.30
    policy_replaced_min_runs: int = 5

    @staticmethod
    def from_settings(settings: Settings) -> AlertThresholds:
        return AlertThresholds(
            lease_seconds=settings.agent_lease_seconds,
            stuck_run_heartbeats=settings.alert_stuck_run_heartbeats,
            outbox_backlog=settings.alert_outbox_backlog,
            outbox_age_seconds=settings.alert_outbox_age_seconds,
            error_rate=settings.alert_error_rate,
            error_rate_min_runs=settings.alert_error_rate_min_runs,
            error_window_minutes=settings.alert_error_window_minutes,
            daily_spend_inr=settings.alert_daily_spend_inr,
            llm_failure_rate=settings.alert_llm_failure_rate,
            llm_retry_rate=settings.alert_llm_retry_rate,
            llm_min_calls=settings.alert_llm_min_calls,
            zero_tool_research_rate=settings.alert_zero_tool_research_rate,
            zero_tool_research_min_runs=settings.alert_zero_tool_research_min_runs,
            policy_replaced_rate=settings.alert_policy_replaced_rate,
            policy_replaced_min_runs=settings.alert_policy_replaced_min_runs,
        )


ALERT: Final = "alert"
INFO: Final = "info"


@dataclass(frozen=True)
class Alert:
    """One condition that holds now. `severity` ALERT: something is wrong
    (Sentry, and `fdi-agent health` exits 1). INFO: worth printing, not
    paging -- `health` lists it but stays 0, and Sentry never sees it."""

    kind: str
    message: str
    value: float
    threshold: float
    details: Mapping[str, object] = field(default_factory=dict)
    severity: str = ALERT


async def check_alerts(session: AsyncSession, thresholds: AlertThresholds, prices: SpendCap,
                       *, now: datetime | None = None) -> list[Alert]:
    """Every alert condition that holds right now (read-only)."""
    now = now or datetime.now(UTC)
    alerts: list[Alert] = []

    # Stuck: running, and the newest Run event is older than N leases.
    quiet = timedelta(seconds=thresholds.lease_seconds * thresholds.stuck_run_heartbeats)
    last_event = (select(AgentEventRow.run_id, func.max(AgentEventRow.created_at).label("at"))
                  .group_by(AgentEventRow.run_id).subquery())
    stuck = list((await session.execute(
        select(AgentRunRow.id)
        .outerjoin(last_event, last_event.c.run_id == AgentRunRow.id)
        .where(AgentRunRow.status == RunStatus.RUNNING.value,
               func.coalesce(last_event.c.at, AgentRunRow.started_at,
                             AgentRunRow.created_at) < now - quiet)
        .order_by(AgentRunRow.created_at).limit(20)
    )).scalars())
    if stuck:
        alerts.append(Alert(
            STUCK_RUN, f"{len(stuck)} Agent run(s) running with no event for "
                       f"{int(quiet.total_seconds())}s", len(stuck), 0,
            {"run_ids": ",".join(stuck)}))

    # Outbox backlog.
    unsent, oldest = (await session.execute(
        select(func.count(OutboxEventRow.id), func.min(OutboxEventRow.created_at))
        .where(OutboxEventRow.published_at.is_(None)))).one()
    unsent = int(unsent or 0)
    age = (now - oldest).total_seconds() if oldest is not None else 0.0
    if unsent > thresholds.outbox_backlog or age > thresholds.outbox_age_seconds:
        alerts.append(Alert(
            OUTBOX_BACKLOG, f"{unsent} unsent outbox message(s); the oldest is {int(age)}s old",
            unsent, thresholds.outbox_backlog, {"oldest_age_seconds": int(age)}))

    # Error rate over the window.
    since = now - timedelta(minutes=thresholds.error_window_minutes)
    rows = (await session.execute(
        select(AgentRunRow.status, func.count(AgentRunRow.id))
        .where(AgentRunRow.status.in_(_FINISHED), AgentRunRow.finished_at >= since)
        .group_by(AgentRunRow.status))).all()
    counts = {str(s): int(n) for s, n in rows}
    finished = sum(counts.values())
    failed = counts.get(RunStatus.FAILED.value, 0)
    if finished >= thresholds.error_rate_min_runs and failed / finished >= thresholds.error_rate:
        alerts.append(Alert(
            ERROR_RATE, f"{failed} of {finished} Agent runs failed in the last "
                        f"{thresholds.error_window_minutes} min", round(failed / finished, 3),
            thresholds.error_rate, {"failed": failed, "finished": finished}))

    # Today's total spend.
    if thresholds.daily_spend_inr > 0:
        start, _ = prices.window(now)
        usd = (await session.execute(
            select(func.coalesce(func.sum(cost_usd_expr(LlmUsageEvent, prices)), 0))
            .where(LlmUsageEvent.created_at >= start))).scalar_one()
        spent = float(usd) * prices.usd_to_inr
        if spent > thresholds.daily_spend_inr:
            alerts.append(Alert(
                DAILY_SPEND, f"model spend today is INR {spent:.2f}", round(spent, 2),
                thresholds.daily_spend_inr))

    alerts += await _llm_call_alerts(session, thresholds, since)
    alerts += await _run_quality_alerts(session, thresholds, since)
    alerts += await _code_draft_alerts(session)
    return alerts


async def _code_draft_alerts(session: AsyncSession) -> list[Alert]:
    """Prompts the code changed that no one has approved yet (spec 5.9).
    Informational: a deploy routinely brings them (only local drafts them;
    prod logs code drift instead), and the owner approves them on the
    screen -- nothing is broken until then, live keeps serving."""
    rows = (await session.execute(
        select(PromptVersionRow.prompt_name, PromptVersionRow.code_revision)
        .where(PromptVersionRow.status == "draft", PromptVersionRow.origin == "code")
        .order_by(PromptVersionRow.prompt_name))).all()
    if not rows:
        return []
    parts = [f"{name} (from code {rev[:7]})" if rev else f"{name} (from code)"
             for name, rev in rows]
    return [Alert(LLM_REGISTRY_CODE_DRAFTS, ", ".join(parts), len(rows), 0,
                  {"prompts": ",".join(str(n) for n, _ in rows)}, severity=INFO)]


async def _llm_call_alerts(session: AsyncSession, thresholds: AlertThresholds,
                           since: datetime) -> list[Alert]:
    """`llm_failure_rate` and `llm_retry_rate`, from the usage ledger."""
    e = LlmUsageEvent
    calls, failed, retried = (await session.execute(
        select(func.count(e.id),
               func.count(e.id).filter(e.status == "failed"),
               func.count(e.id).filter(e.attempts > 1))
        .where(e.created_at >= since))).one()
    calls, failed, retried = int(calls or 0), int(failed or 0), int(retried or 0)
    out: list[Alert] = []
    if calls < thresholds.llm_min_calls:
        return out
    window = thresholds.error_window_minutes
    if failed / calls >= thresholds.llm_failure_rate:
        out.append(Alert(
            LLM_FAILURE_RATE, f"{failed} of {calls} model calls failed in the last {window} min",
            round(failed / calls, 3), thresholds.llm_failure_rate,
            {"failed": failed, "calls": calls}))
    if retried / calls >= thresholds.llm_retry_rate:
        out.append(Alert(
            LLM_RETRY_RATE, f"{retried} of {calls} model calls needed a retry in the last "
                            f"{window} min", round(retried / calls, 3),
            thresholds.llm_retry_rate, {"retried": retried, "calls": calls}))
    return out


async def _run_quality_alerts(session: AsyncSession, thresholds: AlertThresholds,
                              since: datetime) -> list[Alert]:
    """`zero_tool_research` and `policy_replaced_rate`, from finished
    supervisor runs and their tasks."""
    r, t = AgentRunRow, AgentTaskRow
    window = thresholds.error_window_minutes
    finished = (r.graph == _SUPERVISOR_GRAPH, r.status.in_(_FINISHED), r.finished_at >= since)
    out: list[Alert] = []

    zero_tool = (select(t.id).where(t.run_id == r.id, t.specialist == _RESEARCH,
                                    t.tool_calls == 0).exists())
    runs, empty = (await session.execute(
        select(func.count(r.id), func.count(r.id).filter(zero_tool)).where(*finished))).one()
    runs, empty = int(runs or 0), int(empty or 0)
    if runs >= thresholds.zero_tool_research_min_runs and \
            empty / runs >= thresholds.zero_tool_research_rate:
        out.append(Alert(
            ZERO_TOOL_RESEARCH, f"{empty} of {runs} supervisor runs in the last {window} min "
                                "had a research task that made no tool call",
            round(empty / runs, 3), thresholds.zero_tool_research_rate,
            {"runs": runs, "zero_tool_runs": empty}))

    answered = r.result["kind"].astext == "answer"
    replaced = r.result["policy_replaced"].astext == "true"
    answers, swapped = (await session.execute(
        select(func.count(r.id), func.count(r.id).filter(replaced))
        .where(*finished, answered))).one()
    answers, swapped = int(answers or 0), int(swapped or 0)
    if answers >= thresholds.policy_replaced_min_runs and \
            swapped / answers >= thresholds.policy_replaced_rate:
        out.append(Alert(
            POLICY_REPLACED_RATE, f"the answer policy replaced {swapped} of {answers} answers "
                                  f"in the last {window} min",
            round(swapped / answers, 3), thresholds.policy_replaced_rate,
            {"replaced": swapped, "answers": answers}))
    return out


class AlertSink:
    """Sends alerts to Sentry (a warning event per alert, grouped by kind)
    and the log, at most once per kind per cooldown."""

    def __init__(self, *, cooldown_seconds: int = 1_800,
                 clock: object = time.monotonic) -> None:
        self._cooldown = cooldown_seconds
        self._clock = clock
        self._last: dict[str, float] = {}

    def emit(self, alerts: Sequence[Alert]) -> list[Alert]:
        """Send what is not in cooldown; returns what was sent. An INFO
        alert is logged at info level, never sent."""
        import sentry_sdk

        now = self._clock()  # type: ignore[operator]
        sent: list[Alert] = []
        for a in alerts:
            if a.severity == INFO:
                log.info("agent.alert_info", kind=a.kind, message=a.message)
                continue
            last = self._last.get(a.kind)
            if last is not None and now - last < self._cooldown:
                continue
            self._last[a.kind] = now
            log.warning("agent.alert", kind=a.kind, message=a.message, value=a.value,
                        threshold=a.threshold, **{f"detail_{k}": v for k, v in a.details.items()})
            with sentry_sdk.new_scope() as scope:
                scope.fingerprint = ["fdi-alert", a.kind]
                scope.set_tag("alert", a.kind)
                scope.set_context("alert", {"value": a.value, "threshold": a.threshold,
                                            **dict(a.details)})
                sentry_sdk.capture_message(f"[{a.kind}] {a.message}", level="warning")
            sent.append(a)
        return sent


# --------------------------------------------------------------------------
# Activity retention
# --------------------------------------------------------------------------


async def _summary(session: AsyncSession, run_id: str) -> dict[str, object]:
    events = (await session.execute(
        select(AgentEventRow.type, func.count(), func.min(AgentEventRow.created_at),
               func.max(AgentEventRow.created_at))
        .where(AgentEventRow.run_id == run_id).group_by(AgentEventRow.type))).all()
    tools = (await session.execute(
        select(AgentToolInvocationRow.tool, AgentToolInvocationRow.status, func.count())
        .where(AgentToolInvocationRow.run_id == run_id)
        .group_by(AgentToolInvocationRow.tool, AgentToolInvocationRow.status))).all()
    firsts = [f for _, _, f, _ in events if f is not None]
    lasts = [last for _, _, _, last in events if last is not None]
    by_tool: dict[str, dict[str, int]] = {}
    for tool, status, n in tools:
        by_tool.setdefault(str(tool), {})[str(status)] = int(n)
    return {
        "events": {str(t): int(n) for t, n, _, _ in events},
        "event_total": sum(int(n) for _, n, _, _ in events),
        "first_event_at": min(firsts).isoformat() if firsts else None,
        "last_event_at": max(lasts).isoformat() if lasts else None,
        "tool_calls": by_tool,
        "tool_failures": sum(v for t in by_tool.values() for s, v in t.items()
                             if s != "completed"),
    }


async def summarise_activity(session_factory: async_sessionmaker[AsyncSession], *,
                             retention_days: int, limit: int = 200, dry_run: bool = False,
                             now: datetime | None = None) -> list[str]:
    """Summarise and delete the events and tool audit of runs past retention
    (checkpoints already purged). Each run is its own transaction. Returns
    the run ids (those that would be, on a dry run)."""
    cutoff = (now or datetime.now(UTC)) - timedelta(days=retention_days)
    async with session_factory() as s:
        run_ids = list((await s.execute(
            select(AgentRunRow.id)
            .where(AgentRunRow.status.in_(_TERMINAL), AgentRunRow.finished_at < cutoff,
                   AgentRunRow.checkpoint_purged_at.is_not(None),
                   AgentRunRow.activity_summarised_at.is_(None))
            .order_by(AgentRunRow.finished_at).limit(limit))).scalars())
    if dry_run:
        return run_ids
    for run_id in run_ids:
        async with session_factory() as s:
            summary = await _summary(s, run_id)
            await s.execute(update(AgentRunRow).where(AgentRunRow.id == run_id).values(
                activity_summary=summary, activity_summarised_at=func.now()))
            await s.execute(delete(AgentToolInvocationRow)
                            .where(AgentToolInvocationRow.run_id == run_id))
            await s.execute(delete(AgentEventRow).where(AgentEventRow.run_id == run_id))
            await s.commit()
        log.info("agent_activity.summarised", run_id=run_id)
    return run_ids


# --------------------------------------------------------------------------
# Spend views (design §16.2)
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class SpendRow:
    day: str
    user_id: str | None
    calls: int
    input_tokens: int
    output_tokens: int
    inr: float


@dataclass(frozen=True)
class SpendReport:
    by_day: list[SpendRow]
    by_invitee: list[SpendRow]
    completed_tasks: int
    agent_inr: float

    @property
    def inr_per_completed_task(self) -> float | None:
        return round(self.agent_inr / self.completed_tasks, 4) if self.completed_tasks else None


async def spend_report(session: AsyncSession, prices: SpendCap, *, days: int = 7,
                       now: datetime | None = None) -> SpendReport:
    """Model spend over the last `days` days: per day, per Invitee per day,
    and Agent-run spend per completed Agent task."""
    now = now or datetime.now(UTC)
    since = now - timedelta(days=days)
    e = LlmUsageEvent
    day = func.to_char(func.date_trunc("day", e.created_at), "YYYY-MM-DD")
    owner = func.coalesce(e.user_id, AgentRunRow.user_id)
    cost = cost_usd_expr(e, prices)
    rows = (await session.execute(
        select(day, owner, func.count(e.id), func.sum(e.input_tokens), func.sum(e.output_tokens),
               func.sum(cost))
        .select_from(e).outerjoin(AgentRunRow, AgentRunRow.id == e.agent_run_id)
        .where(e.created_at >= since).group_by(day, owner).order_by(day, owner))).all()

    def row(d: object, u: object, n: int | None, i: int | None, o: int | None,
            usd: Decimal | None) -> SpendRow:
        return SpendRow(str(d), str(u) if u is not None else None, int(n or 0), int(i or 0),
                        int(o or 0), round(float(usd or 0) * prices.usd_to_inr, 4))

    by_invitee = [row(*r) for r in rows]
    days_map: dict[str, list[SpendRow]] = {}
    for r in by_invitee:
        days_map.setdefault(r.day, []).append(r)
    by_day = [SpendRow(d, None, sum(x.calls for x in rs), sum(x.input_tokens for x in rs),
                       sum(x.output_tokens for x in rs), round(sum(x.inr for x in rs), 4))
              for d, rs in sorted(days_map.items())]
    agent_usd = (await session.execute(
        select(func.coalesce(func.sum(cost), 0))
        .where(e.created_at >= since, e.agent_run_id.is_not(None)))).scalar_one()
    completed = int((await session.execute(
        select(func.count(AgentTaskRow.id))
        .where(AgentTaskRow.status == "completed", AgentTaskRow.finished_at >= since)
    )).scalar_one())
    return SpendReport(by_day=by_day, by_invitee=by_invitee, completed_tasks=completed,
                       agent_inr=round(float(agent_usd) * prices.usd_to_inr, 4))
