"""The Agent run lifecycle -- the one interface the API and the worker use (S6).

    submit   validate, create the run (+ its Agent task) and its outbox row in
             ONE transaction; publish after commit (ADR-0010)
    execute  claim the run's lease for this delivery, build its graph, start
             it or resume it from its last checkpoint, persist the outcome
    cancel   flag the run; its worker stops at the next step and writes
             nothing more
    decide   answer a pending Approval; the run is re-dispatched and resumes
    resume   re-dispatch a failed run that has a checkpoint
    reads    status, tasks, events from a sequence number

Where things live (design §5.3, ADR-0008): the run's application record
(request, status, budget and usage, result, error) is `agent_run`; its graph
state is ONLY in LangGraph's checkpoints, thread id = run id. Large content
(tool results) stays out of graph state: it is on `agent_tool_invocation`,
and state carries the calls, not their results.

The runtime, not the model, enforces everything that bounds a run: the
budget (`fdi.modules.agents.domain.runtime.budget_stop`) and cancellation are checked by
`RunContext.guard` before every model step and every tool call; a
consequential tool call pauses for an Approval; every write is conditional on
the lease this worker holds, so a worker that lost its run stops cold.

The runtime is three files: `specs` (the lifecycle's errors, the graph-spec
contract and `RuntimeDeps`), `execution` (`RunContext`, the context a run's nodes
call into) and this one (`AgentRunService`, the operator's `fail_stuck_run` and the
agent-run topic's stale sweep).
"""

import asyncio
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace

import structlog
from langchain_core.runnables import RunnableConfig
from langgraph.types import Command
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.infrastructure.llm.model_policy import (
    RetryBudget,
    bind_retry_budget,
    current_retry_budget,
    reset_retry_budget,
)
from fdi.modules.agents.domain.runtime import (
    APPROVAL_NOTE_MAX_CHARS,
    TERMINAL_RUN_STATUSES,
    ApprovalStatus,
    Budget,
    EventType,
    RunStatus,
    TaskStatus,
    approval_note,
    event,
    run_finished_event,
)
from fdi.modules.agents.models import AgentRunRow
from fdi.modules.agents.repositories.conversations import ConversationRepository
from fdi.modules.agents.repositories.runs import AgentRunRepository
from fdi.modules.agents.runtime.execution import (
    RunContext,
    task_completed_event,
    task_started_event,
)
from fdi.modules.agents.runtime.specs import (
    DURABILITY,
    GraphSpec,
    RunCancelled,
    RunConflict,
    RunNotFound,
    RunOutcome,
    RunRejected,
    RuntimeDeps,
    code_versions,
)
from fdi.modules.jobs import (
    TOPIC_AGENT_RUN,
    JobRepository,
    LeaseKeeper,
    LeaseLost,
    OutboxRepository,
    StaleSweeperRegistry,
    agent_run_message,
    renewal_interval,
)
from fdi.modules.llmops import Overrides, PinnedVersions
from fdi.modules.llmops.domain import run_quality
from fdi.modules.llmops.domain.gate import LLM_EVAL_JOB
from fdi.modules.llmops.domain.run_quality import Score
from fdi.modules.usage import SpendCap, admit_spend
from fdi.observability import tracing

log = structlog.get_logger(__name__)


# --------------------------------------------------------------------------
# The service.
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Submitted:
    run_id: str
    outbox_id: str


@dataclass(frozen=True)
class _Pin:
    """The versions read for a run before its claim, to be stored by it."""

    stored: Mapping[str, object] | None  # `agent_run.versions` it was read for
    versions: PinnedVersions
    record: Mapping[str, object] | None  # what to store; None keeps `stored`
    job_kind: str | None
    error: str | None = None  # why the run is rejected


class AgentRunService:
    def __init__(self, deps: RuntimeDeps) -> None:
        self._deps = deps

    def _spec(self, graph: str) -> GraphSpec:
        spec = self._deps.graphs.get(graph)
        if spec is None:
            raise RunRejected(f"unknown agent graph {graph!r}")
        return spec

    # ------------------------------------------------------------- submit

    @staticmethod
    async def submit(
        session: AsyncSession,
        spec: GraphSpec,
        *,
        user_id: str,
        request: str,
        params: Mapping[str, object],
        base_budget: Budget,
        correlation_id: str,
        api_job_id: str | None = None,
        company_id: str | None = None,
        conversation_id: str | None = None,
        research_session_id: str | None = None,
        spend_cap: SpendCap | None = None,
    ) -> Submitted:
        """Create the run, its Agent tasks, its first event and its outbox
        row in the CALLER's transaction (the caller commits, then publishes
        the outbox row). Static: submitting needs no runtime clients.

        S10: under a `spend_cap`, an Invitee who has spent today's cap is
        refused (`DailySpendExceeded`), and what is left of it becomes the
        run's token allowance. The submitting request's trace context is
        stored so the worker's spans join its trace."""
        if not request.strip():
            raise RunRejected("the request is empty")
        budget = spec.budget(base_budget, params)
        allowance = await admit_spend(session, user_id, spend_cap)
        if allowance is not None:
            current = budget.daily_allowance_tokens
            budget = replace(budget, daily_allowance_tokens=allowance if current is None
                             else min(current, allowance))
        run_id = str(uuid.uuid4())
        repo = AgentRunRepository(session)
        await repo.create(
            run_id=run_id, user_id=user_id, graph=spec.name, request=request, params=params,
            budget=budget.as_dict(), correlation_id=correlation_id, api_job_id=api_job_id,
            company_id=company_id, conversation_id=conversation_id,
            research_session_id=research_session_id, trace_parent=tracing.inject(),
        )
        for specialist, description in spec.tasks(request):
            await repo.create_task(run_id=run_id, specialist=specialist,
                                   description=description)
        await repo.append_event(run_id, event(EventType.RUN_QUEUED, graph=spec.name))
        outbox_id = await OutboxRepository(session).add(
            TOPIC_AGENT_RUN, agent_run_message(run_id, 1, correlation_id))
        return Submitted(run_id=run_id, outbox_id=outbox_id)

    # ------------------------------------------------------------- control

    @staticmethod
    async def cancel(session: AsyncSession, run_id: str, user_id: str) -> AgentRunRow:
        """Request cancellation of one of the caller's runs. A run no worker
        holds is cancelled at once; a running one at its worker's next step.
        Idempotent; a finished run is a conflict."""
        repo = AgentRunRepository(session)
        run = await repo.get_for_user(run_id, user_id)
        if run is None:
            raise RunNotFound(f"agent run {run_id} not found")
        if run.status in TERMINAL_RUN_STATUSES:
            if run.status == RunStatus.CANCELLED.value:
                return run
            raise RunConflict(f"agent run {run_id} has already finished: it is {run.status}")
        first_request = run.cancel_requested_at is None
        updated = await repo.request_cancel(run_id)
        if updated is None:
            raise RunConflict(f"agent run {run_id} has already finished")
        if updated.status == RunStatus.CANCELLED.value:
            await repo.withdraw_pending_approvals(run_id)
            await repo.append_event(run_id, event(EventType.RUN_CANCELLED))
            if updated.api_job_id:
                await JobRepository(session).mark_failed(updated.api_job_id,
                                                         "cancelled by the Invitee")
            await _conversation_notice(session, updated, "cancelled by the Invitee")
        elif first_request:
            await repo.append_event(run_id, event(EventType.RUN_CANCEL_REQUESTED))
        return updated

    @staticmethod
    async def decide_approval(
        session: AsyncSession, run_id: str, approval_id: str, *, user_id: str, approve: bool,
        note: str | None = None,
    ) -> tuple[AgentRunRow, str]:
        """Record the caller's decision on a pending Approval of their run --
        with their optional note (UX4, #85) -- and re-dispatch the run
        (returns the run and the outbox row to publish)."""
        note = approval_note(note)
        if note is not None and len(note) > APPROVAL_NOTE_MAX_CHARS:
            raise RunRejected(f"a note is at most {APPROVAL_NOTE_MAX_CHARS} characters")
        repo = AgentRunRepository(session)
        run = await repo.get_for_user(run_id, user_id)
        if run is None:
            raise RunNotFound(f"agent run {run_id} not found")
        approval = await repo.approval(run_id, approval_id)
        if approval is None:
            raise RunNotFound(f"approval {approval_id} not found")
        if approval.status != ApprovalStatus.PENDING.value:
            raise RunConflict(f"approval {approval_id} is already {approval.status}")
        if run.status != RunStatus.AWAITING_APPROVAL.value:
            raise RunConflict(f"agent run {run_id} is not awaiting approval: it is {run.status}")
        if not await repo.decide_approval(run_id, approval_id, approve=approve, user_id=user_id,
                                          note=note):
            raise RunConflict(f"approval {approval_id} was decided concurrently")
        version = await repo.redispatch(run_id, from_statuses=(RunStatus.AWAITING_APPROVAL.value,))
        if version is None:
            raise RunConflict(f"agent run {run_id} is no longer awaiting approval")
        await repo.append_event(run_id, event(
            EventType.APPROVAL_DECIDED, approval_id=approval_id,
            decision="approved" if approve else "rejected", note=note,
            action=approval.action, decided_by=user_id,
            decided_by_email=await repo.user_email(user_id)))
        outbox_id = await OutboxRepository(session).add(
            TOPIC_AGENT_RUN, agent_run_message(run_id, version, run.correlation_id))
        refreshed = await repo.get(run_id)
        assert refreshed is not None
        return refreshed, outbox_id

    @staticmethod
    async def resume(session: AsyncSession, run_id: str, user_id: str) -> tuple[AgentRunRow, str]:
        """Re-dispatch one of the caller's FAILED runs from its last checkpoint.
        A run whose checkpoints were purged has nothing to resume from. A run
        that failed before its first checkpoint (S10: e.g. the model was
        unreachable at its first step) starts again from the beginning --
        nothing it did is lost, and tool calls are deduplicated anyway."""
        repo = AgentRunRepository(session)
        run = await repo.get_for_user(run_id, user_id)
        if run is None:
            raise RunNotFound(f"agent run {run_id} not found")
        if run.status != RunStatus.FAILED.value:
            raise RunConflict(f"only a failed run can be resumed; agent run {run_id} is "
                              f"{run.status}")
        if run.checkpoint_purged_at is not None:
            raise RunConflict(f"agent run {run_id} has no checkpoint to resume from")
        version = await repo.redispatch(run_id, from_statuses=(RunStatus.FAILED.value,))
        if version is None:
            raise RunConflict(f"agent run {run_id} is no longer failed")
        if run.api_job_id:
            job = await JobRepository(session).get(run.api_job_id)
            if job is not None:
                job.status, job.error = "queued", None
        outbox_id = await OutboxRepository(session).add(
            TOPIC_AGENT_RUN, agent_run_message(run_id, version, run.correlation_id))
        refreshed = await repo.get(run_id)
        assert refreshed is not None
        return refreshed, outbox_id

    # ------------------------------------------------------------- execute

    async def execute(self, run_id: str, dispatch_version: int) -> str:
        """Run one delivery of one run to its next resting point: finished,
        awaiting an Approval, cancelled -- or nothing, if this delivery is a
        duplicate. Returns what happened (for logs and tests).

        An unexpected exception marks the run failed (its checkpoint kept, so
        it can be resumed) and re-raises, so Celery and Sentry see the crash.

        S10: the delivery is one `agent.run` span, continuing the trace of the
        request that submitted the run, with the run's correlation attributes
        bound for every span and log line under it."""
        ids: dict[str, str | None] = {"run_id": run_id}
        graph: str | None = None
        trace_parent: str | None = None
        request: str | None = None
        async with self._deps.session_factory() as s:
            meta = await AgentRunRepository(s).get(run_id)
            if meta is not None:
                # O2: a Conversation's or Research session's runs are one
                # session of traces (spec §5.6).
                ids |= {"user_id": meta.user_id, "company_id": meta.company_id,
                        "correlation_id": meta.correlation_id,
                        "conversation_id": meta.conversation_id,
                        "research_session_id": meta.research_session_id}
                graph, trace_parent, request = meta.graph, meta.trace_parent, meta.request
            await s.rollback()
        with tracing.bind(**ids), tracing.span(
                "agent.run", {"fdi.graph": graph, "fdi.dispatch_version": dispatch_version},
                parent=tracing.extract(trace_parent)) as s_:
            # O3: the run's input is the Invitee's request (content: Langfuse
            # only, never Sentry -- ADR-0024).
            if request:
                tracing.content(s_, "fdi.content.prompt", request)
            # Sized from the run's budget once it is claimed (_execute).
            retries = bind_retry_budget(RetryBudget(0))
            try:
                outcome = await self._execute(run_id, dispatch_version)
            finally:
                reset_retry_budget(retries)
            tracing.set_attributes(s_, {"fdi.outcome": outcome})
            return outcome

    async def _execute(self, run_id: str, dispatch_version: int) -> str:
        token = str(uuid.uuid4())
        deps = self._deps
        # Before the claim, never inside it (#174): a registry read that
        # stalls must not hold the run's row locks.
        pin = await self._read_pin(run_id)
        async with deps.session_factory() as s:
            repo = AgentRunRepository(s)
            claim = await repo.claim(run_id, dispatch_version, lease_token=token,
                                     stale_seconds=deps.lease_seconds)
            if not claim.claimed:
                await s.rollback()
                log.info("agent_run.not_claimed", run_id=run_id,
                         dispatch_version=dispatch_version, reason=claim.reason)
                return claim.reason
            run = claim.run
            assert run is not None
            if pin is None or run.versions != pin.stored:
                # Another delivery claimed the run, stored its pin and was
                # lost while this one read its own: start over from that pin.
                await s.rollback()
                log.info("agent_run.pinned_elsewhere", run_id=run_id)
                return await self._execute(run_id, dispatch_version)
            tasks = await repo.tasks(run_id)
            task_id = tasks[0].id if tasks else None
            if claim.resumed:
                await repo.append_event(run_id, event(EventType.RUN_RESUMED,
                                                      dispatch_version=dispatch_version))
            else:
                await repo.append_event(run_id, event(EventType.RUN_STARTED))
                for task in tasks:
                    await repo.set_task_status(task.id, TaskStatus.RUNNING, attempt=True)
                    await repo.append_event(run_id, task_started_event(
                        task.id, task.specialist, task.description))
                    await repo.append_event(run_id, event(
                        EventType.AGENT_STARTED, agent=task.specialist, task_id=task.id))
            if run.api_job_id:
                await JobRepository(s).mark_running(run.api_job_id)
            if pin.record is not None:
                run.versions = dict(pin.record)  # with the lease, or not at all
            await s.commit()

        log.info("agent_run.claimed", run_id=run_id, dispatch_version=dispatch_version,
                 resumed=claim.resumed, graph=run.graph)
        if pin.error is not None:
            await self._finish_failed(run, token, task_id, pin.error)
            return "failed"
        try:
            spec = self._spec(run.graph)
        except RunRejected as exc:
            await self._finish_failed(run, token, task_id, str(exc))
            return "failed"

        async def renew() -> None:
            async with deps.session_factory() as rs:
                await AgentRunRepository(rs).renew(run_id, token)
                await rs.commit()

        try:
            async with (
                LeaseKeeper(renew, interval=renewal_interval(deps.lease_seconds)) as keeper,
                deps.checkpointer() as saver,
            ):
                ctx = RunContext(deps, run, token, task_id, keeper, pinned=pin.versions,
                                 eval_run=pin.job_kind == LLM_EVAL_JOB)
                # S10: the model-call policy's retries spend this run's budget.
                bound = current_retry_budget()
                if bound is not None:
                    bound.remaining = ctx.budget.max_model_retries
                graph = spec.build(ctx).compile(checkpointer=saver)
                budget = ctx.budget
                config: RunnableConfig = {
                    "configurable": {"thread_id": run_id},
                    # A backstop under the budget, never the thing that stops
                    # a run: two supersteps per model step, plus slack.
                    "recursion_limit": (
                        spec.recursion_limit(budget) if hasattr(spec, "recursion_limit")
                        else 2 * (budget.max_steps or 50) + 10),
                }
                snapshot = await graph.aget_state(config)
                if snapshot.interrupts:
                    # The decision itself is read from agent_approval by the
                    # node; the resume value only releases the interrupt.
                    final = await graph.ainvoke(Command(resume=True), config,
                                                durability=DURABILITY)
                elif snapshot.values and not snapshot.next:
                    # The graph finished, but its outcome was never recorded
                    # (the worker died in between): record it, run nothing.
                    final = dict(snapshot.values)
                elif snapshot.values:
                    final = await graph.ainvoke(None, config, durability=DURABILITY)
                else:
                    final = await graph.ainvoke(spec.initial_state(run), config,
                                                durability=DURABILITY)
                if "__interrupt__" in final:
                    await self._park(run, token)
                    return "awaiting_approval"
                outcome = await spec.outcome(ctx, final)
        except RunCancelled:
            await self._finish_cancelled(run, token, task_id)
            return "cancelled"
        except LeaseLost:
            log.warning("agent_run.lease_lost", run_id=run_id)
            return "lease_lost"
        except RunRejected as exc:
            await self._finish_failed(run, token, task_id, str(exc))
            return "failed"
        except Exception as exc:
            await self._finish_failed(run, token, task_id, f"{type(exc).__name__}: {exc}")
            raise
        return await self._finish_done(run, token, task_id, outcome)

    async def _read_pin(self, run_id: str) -> _Pin | None:
        """`_pin` for the run as it is now, with no session open while the
        registry is read. None: there is no such run (the claim says so)."""
        async with self._deps.session_factory() as s:
            run = await AgentRunRepository(s).get(run_id)
            if run is None:
                return None
            job = await JobRepository(s).get(run.api_job_id) if run.api_job_id else None
        stored, job_kind = run.versions, job.kind if job is not None else None
        try:
            pinned = await self._pin(run, job_kind)
        except RunRejected as exc:
            return _Pin(stored, code_versions(self._deps.prompts), None, job_kind, str(exc))
        record = None if stored is not None and _is_pin_record(stored) \
            else {**pinned.as_record(), "graph": run.graph}
        return _Pin(stored, pinned, record, job_kind)

    async def _pin(self, run: AgentRunRow, job_kind: str | None) -> PinnedVersions:
        """The versions this run uses for its whole life (spec sec 5.2),
        resolved before its claim, which stores them (`_execute`).

        A run that pinned before (a resume, a redelivery) re-pins from its
        stored record -- the exact versions, never what is live now. A new run
        pins what is live; its `llm_overrides` (draft ids) count only when
        its API job (of kind `job_kind`) is an `llm_eval` job, and are ignored
        otherwise. A registry that cannot be read for them rejects the run --
        it never falls back to live, which would report live's scores as the
        draft's."""
        registry = self._deps.registry
        if run.versions is not None and _is_pin_record(run.versions):
            return code_versions(self._deps.prompts) if registry is None \
                else await registry.pin_from_record(run.versions)
        overrides = _overrides(run.params.get("llm_overrides"))
        pinned: PinnedVersions | None = None
        if overrides is not None:
            if job_kind != LLM_EVAL_JOB:
                log.warning("agent_run.llm_overrides_ignored", run_id=run.id, job_kind=job_kind)
            elif registry is None:
                raise RunRejected("llm_overrides need the prompt and model registry")
            else:
                try:
                    pinned = await registry.pin_with_overrides(overrides)
                except ValueError as exc:
                    raise RunRejected(f"invalid llm_overrides: {exc}") from exc
                except Exception as exc:  # noqa: BLE001 -- a DB error rejects the run
                    raise RunRejected(
                        "the prompt and model registry could not be read for llm_overrides: "
                        f"{type(exc).__name__}: {exc}") from exc
        if pinned is None:
            pinned = (code_versions(self._deps.prompts) if registry is None
                      else await registry.pin())
        return pinned

    # ------------------------------------------------------------- finishing

    async def _finish_done(self, run: AgentRunRow, token: str, task_id: str | None,
                           outcome: RunOutcome) -> str:
        try:
            async with self._deps.session_factory() as s:
                repo = AgentRunRepository(s)
                progress = await repo.renew(run.id, token)
                if progress.cancel_requested:
                    # Cancelled after the last step but before this write:
                    # the Invitee asked first, so nothing is published.
                    await s.rollback()
                    await self._finish_cancelled(run, token, task_id)
                    return "cancelled"
                quality = await _quality(repo, run.id, task_id, outcome)
                await repo.finish(run.id, token, status=outcome.status,
                                  result={**outcome.result,
                                          "quality": run_quality.as_record(quality)},
                                  stop_reason=outcome.stop_reason.value if outcome.stop_reason
                                  else None,
                                  versions=dict(outcome.versions) if outcome.versions
                                  else None)
                if run.conversation_id and outcome.reply is not None:
                    r = outcome.reply
                    message = await ConversationRepository(s).add_message(
                        run.conversation_id, role="assistant", kind=r.kind, text=r.text,
                        run_id=run.id, claims=r.claims, not_verified=r.not_verified,
                        citations=r.citations, scope=r.scope)
                    # UX3 (ADR-0019): the stored answer replaces whatever was
                    # streamed; the Conversation's event stream attaches the
                    # message itself, so the event stays flat.
                    await repo.append_event(run.id, event(
                        EventType.ANSWER_COMPLETED, message_id=message.id, kind=r.kind,
                        verified=sum(1 for c in r.claims if c.get("status") == "verified"),
                        not_verified=len(r.not_verified), citations=len(r.citations)))
                if task_id is not None:
                    await repo.set_task_status(task_id, TaskStatus.COMPLETED,
                                               result_ref=f"agent_run:{run.id}")
                    task = await repo.get_task(task_id)
                    await repo.append_event(run.id, task_completed_event(
                        task_id, TaskStatus.COMPLETED.value,
                        specialist=task.specialist if task else None,
                        description=task.description if task else None))
                await repo.append_event(run.id, run_finished_event(
                    outcome.status, stop_reason=outcome.stop_reason,
                    citations=outcome.citations))
                if run.api_job_id:
                    await JobRepository(s).mark_succeeded(run.api_job_id, outcome.job_result)
                await s.commit()
        except LeaseLost:
            log.warning("agent_run.lease_lost_at_finish", run_id=run.id)
            return "lease_lost"
        log.info("agent_run.finished", run_id=run.id, status=outcome.status.value,
                 stop_reason=outcome.stop_reason)
        await self._push_scores(quality)
        return outcome.status.value

    async def _push_scores(self, quality: Sequence[Score]) -> None:
        """The run's scores onto its trace (the `agent.run` span this
        delivery runs under), after the commit. Never fails the run."""
        sink = self._deps.score_sink
        trace_id = tracing.current_trace_id()
        if sink is None or trace_id is None:
            return
        try:
            await asyncio.to_thread(sink, trace_id, list(quality))
        except Exception as exc:  # noqa: BLE001 -- the sink should not raise; never fail
            log.warning("agent_run.scores_failed", error=repr(exc))

    async def _park(self, run: AgentRunRow, token: str) -> None:
        """Release the run while it waits on a person."""
        try:
            async with self._deps.session_factory() as s:
                await AgentRunRepository(s).finish(run.id, token,
                                                   status=RunStatus.AWAITING_APPROVAL)
                await s.commit()
        except LeaseLost:
            log.warning("agent_run.lease_lost_at_park", run_id=run.id)
            return
        log.info("agent_run.awaiting_approval", run_id=run.id)

    async def _finish_cancelled(self, run: AgentRunRow, token: str,
                                task_id: str | None) -> None:
        try:
            async with self._deps.session_factory() as s:
                repo = AgentRunRepository(s)
                await repo.finish(run.id, token, status=RunStatus.CANCELLED)
                await repo.withdraw_pending_approvals(run.id)
                if task_id is not None:
                    await repo.set_task_status(task_id, TaskStatus.CANCELLED)
                await repo.append_event(run.id, event(EventType.RUN_CANCELLED))
                if run.api_job_id:
                    await JobRepository(s).mark_failed(run.api_job_id,
                                                       "cancelled by the Invitee")
                await _conversation_notice(s, run, "cancelled by the Invitee")
                await s.commit()
        except LeaseLost:
            log.warning("agent_run.lease_lost_at_cancel", run_id=run.id)
            return
        log.info("agent_run.cancelled", run_id=run.id)

    async def _finish_failed(self, run: AgentRunRow, token: str, task_id: str | None,
                             error: str) -> None:
        """Best-effort: bookkeeping must never mask the cause (workers/tasks.py
        rule 5)."""
        log.warning("agent_run.failed", run_id=run.id, error=error)
        try:
            async with self._deps.session_factory() as s:
                repo = AgentRunRepository(s)
                await repo.finish(run.id, token, status=RunStatus.FAILED, error=error)
                if task_id is not None:
                    await repo.set_task_status(task_id, TaskStatus.FAILED, error=error)
                await repo.append_event(run.id, run_finished_event(RunStatus.FAILED,
                                                                   error=error))
                if run.api_job_id:
                    await JobRepository(s).mark_failed(run.api_job_id, error)
                await _conversation_notice(s, run, "it failed; resume the run to try again")
                await s.commit()
        except Exception as exc:  # noqa: BLE001 -- must not mask the cause
            log.error("agent_run.mark_failed_failed", run_id=run.id, error=repr(exc))



async def fail_stuck_run(session: AsyncSession, run_id: str, *, reason: str) -> bool:
    """Mark a queued or running run failed (an operator's runbook action for
    a stuck run, S10): its open tasks fail, its job fails, its Conversation
    says so, and it stays resumable from its checkpoint. The caller commits.
    False if the run was not queued or running."""
    repo = AgentRunRepository(session)
    error = f"stopped by an operator: {reason}"[:500]
    run = await repo.fail_unowned(run_id, error)
    if run is None:
        return False
    for task in await repo.tasks(run_id):
        if task.status in (TaskStatus.PENDING.value, TaskStatus.RUNNING.value):
            await repo.set_task_status(task.id, TaskStatus.FAILED, error=error)
    await repo.withdraw_pending_approvals(run_id)
    await repo.append_event(run_id, run_finished_event(RunStatus.FAILED, error=error))
    if run.api_job_id:
        await JobRepository(session).mark_failed(run.api_job_id, error)
    await _conversation_notice(session, run, "it was stopped; resume the run to try again")
    log.warning("agent_run.failed_by_operator", run_id=run_id, reason=reason)
    return True


async def _conversation_notice(session: AsyncSession, run: AgentRunRow, why: str) -> None:
    """A run in a Conversation that ends without an answer still leaves a
    message saying so, so the thread never shows a question left hanging."""
    if not run.conversation_id:
        return
    repo = ConversationRepository(session)
    if await repo.answer_for_run(run.id) is not None:
        return
    await repo.add_message(run.conversation_id, role="assistant", kind="failure",
                           text=f"This question was not answered: {why}.", run_id=run.id)


async def _quality(repo: AgentRunRepository, run_id: str, task_id: str | None,
                   outcome: RunOutcome) -> list[Score]:
    """The run's quality scores (O5, `fdi.modules.llmops.domain.run_quality`), from its result,
    its tasks (with the flags its graph kept) and its tool calls. The run's
    own task (`task_id`) is finishing with it, so it counts as completed."""
    flags = outcome.task_flags or {}
    tasks = [run_quality.TaskFacts(
        specialist=t.specialist,
        status=TaskStatus.COMPLETED.value if t.id == task_id else t.status,
        tool_calls=t.tool_calls,
        truncated=bool(flags.get(t.id, {}).get("truncated")),
        json_dropped=bool(flags.get(t.id, {}).get("json_dropped")))
        for t in await repo.tasks(run_id)]
    calls = [i.status for i in await repo.invocations(run_id)]
    return run_quality.scores(
        outcome.result, tasks, calls,
        stop_reason=outcome.stop_reason.value if outcome.stop_reason else None)


def _is_pin_record(versions: Mapping[str, object]) -> bool:
    """A pin stored by the claim (`PinnedVersions.as_record()`); a run finished
    before the registry stored only its prompts and model names."""
    return isinstance(versions.get("prompts"), Mapping) and \
        isinstance(versions.get("models"), Mapping) and "hashes" in versions


def _overrides(value: object) -> Overrides | None:
    """A run's `llm_overrides` param ({"prompt_ids": {name: id}, "model_ids":
    {operation: id}}), or None when it has none."""
    if not isinstance(value, Mapping):
        return None
    prompts, models = value.get("prompt_ids"), value.get("model_ids")
    prompt_ids = {str(k): str(v) for k, v in prompts.items()} \
        if isinstance(prompts, Mapping) else {}
    model_ids = {str(k): str(v) for k, v in models.items()} if isinstance(models, Mapping) else {}
    if not prompt_ids and not model_ids:
        return None
    return Overrides(prompt_ids=prompt_ids, model_ids=model_ids)


# --------------------------------------------------------------------------
# The agent-run topic's stale sweep (R3.2: registered with the outbox relay
# at boot, before the API-job sweep).
# --------------------------------------------------------------------------

# The relay's logger: the sweep's lines read as they did when it lived in the
# outbox.
_sweep_log = structlog.get_logger("fdi.modules.jobs.outbox")


async def sweep_stale_runs(s: AsyncSession, lease_seconds: int) -> int:
    """A run `running` under a stale lease is re-dispatched at its CURRENT
    dispatch version (its claim then succeeds because the lease is stale,
    and it resumes from its checkpoint) -- unless its cancel was requested,
    in which case it is cancelled here, since no worker will. A run that
    already has an unsent message is skipped."""
    swept = 0
    runs = AgentRunRepository(s)
    outbox = OutboxRepository(s)
    for run in await runs.stale_running(stale_seconds=lease_seconds):
        if run.cancel_requested_at is not None:
            if await runs.cancel_abandoned(run.id):
                await runs.append_event(run.id, event(EventType.RUN_CANCELLED))
                await runs.withdraw_pending_approvals(run.id)
                if run.api_job_id:
                    await JobRepository(s).mark_failed(run.api_job_id,
                                                       "cancelled by the Invitee")
            _sweep_log.info("outbox.sweep_cancelled", run_id=run.id)
            swept += 1
            continue
        if await outbox.has_unsent(TOPIC_AGENT_RUN, "run_id", run.id):
            continue
        await outbox.add(TOPIC_AGENT_RUN, agent_run_message(
            run.id, run.dispatch_version, run.correlation_id))
        _sweep_log.warning("outbox.sweep_run", run_id=run.id, status=RunStatus.RUNNING.value)
        swept += 1
    return swept


def register_stale_sweepers(registry: StaleSweeperRegistry) -> None:
    registry.register(TOPIC_AGENT_RUN, sweep_stale_runs)
