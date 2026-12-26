"""The per-execution context an Agent run's graph nodes call into (S6):
`RunContext` (lease-guarded writes, cancellation and budget guards, model and tool
calls, Approvals), `traced_node`, and the `task.started` / `task.completed` Run
events.

Cut out of `fdi.modules.agents.runtime.runs` along its "per-execution context"
section; the graph-spec contract it runs under is `fdi.modules.agents.runtime.specs`."""

import asyncio
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.infrastructure.llm.model_policy import ModelCallFailed
from fdi.modules.agents.domain.responses import AgentResponse
from fdi.modules.agents.domain.runtime import (
    APPROVAL_TEXT_MAX_CHARS,
    ERROR_SUMMARY_MAX_CHARS,
    Budget,
    EventType,
    RunEvent,
    StopReason,
    TaskStatus,
    Usage,
    approval_summary,
    bounded,
    budget_stop,
    event,
    task_title,
)
from fdi.modules.agents.models import AgentApprovalRow, AgentRunRow, AgentToolInvocationRow
from fdi.modules.agents.ports import AgentClient
from fdi.modules.agents.repositories.runs import AgentRunRepository
from fdi.modules.agents.runtime.specs import RunCancelled, RunRejected, RuntimeDeps, code_versions
from fdi.modules.agents.tools.retrieval import AgentContext
from fdi.modules.documents import RegistryRepository
from fdi.modules.jobs import LeaseKeeper
from fdi.modules.llmops import PinnedVersions
from fdi.observability import tracing
from fdi.shared.llm.call import CallMeta, Prompt
from fdi.shared.llm.pricing import LlmCallUsage
from fdi.shared.llm.usage import EVAL_SOURCE_PREFIX

log = structlog.get_logger(__name__)


# --------------------------------------------------------------------------
# The per-execution context the graph's nodes call into.
# --------------------------------------------------------------------------


NodeFn = Callable[..., "Awaitable[dict[str, object]]"]


def traced_node(name: str, fn: NodeFn) -> NodeFn:
    """A graph node wrapped in an `agent.node` span (S10, ADR-0015)."""

    async def node(state: object) -> dict[str, object]:
        with tracing.span("agent.node", {"fdi.node": name}):
            return await fn(state)

    node.__name__ = getattr(fn, "__name__", name)
    return node


class RunContext:
    """One execution of one run, as its graph's nodes see it.

    Every method that writes renews the lease in the same transaction, so a
    worker that lost its run raises `LeaseLost` instead of writing; every
    guard reads the cancel flag, so a cancelled run raises `RunCancelled`
    before its next model call or tool call."""

    def __init__(self, deps: RuntimeDeps, run: AgentRunRow, lease_token: str,
                 task_id: str | None, keeper: LeaseKeeper | None = None,
                 pinned: PinnedVersions | None = None, *, eval_run: bool = False) -> None:
        self.deps = deps
        self.run_id = run.id
        self.request = run.request
        self.user_id = run.user_id
        self.research_session_id = run.research_session_id
        self.params: Mapping[str, object] = dict(run.params)
        self.api_job_id = run.api_job_id
        self.correlation_id = run.correlation_id
        self.budget = Budget.from_dict(run.budget)
        self.task_id = task_id
        self._token = lease_token
        self.keeper = keeper
        # The versions this run pinned at claim (spec sec 5.2): every model
        # call it makes, resumes included, uses these and nothing else.
        self.pinned = pinned or code_versions(deps.prompts)
        # A child run of an `llm_eval` job (registry R4): its ledger rows
        # carry the `eval_` source prefix.
        self.eval_run = eval_run

    def _source(self, source: str) -> str:
        return f"{EVAL_SOURCE_PREFIX}{source}" if self.eval_run else source

    def prompt(self, name: str) -> Prompt:
        """The run's pinned version of prompt `name`."""
        return self.pinned.prompt(name)

    def _pinned_meta(self, meta: CallMeta) -> CallMeta:
        if meta.model is not None:
            return meta
        return replace(meta, model=self.pinned.model(meta.operation))

    @property
    def agent_client(self) -> AgentClient:
        if self.deps.agent_client is None:
            raise RunRejected("the agent is not configured: missing agent_client")
        return self.deps.agent_client

    @asynccontextmanager
    async def session(self) -> AsyncIterator[AsyncSession]:
        async with self.deps.session_factory() as s:
            yield s

    def tool_context(self, session: AsyncSession) -> AgentContext:
        return AgentContext(
            session=session, store=self.deps.store, embedder=self.deps.embedder,
            vector_store=self.deps.vector_store, graph_store=self.deps.graph_store,
            default_entity_threshold=self.deps.entity_threshold,
            correlation_id=self.correlation_id, api_job_id=self.api_job_id,
        )

    async def guard(self, next_step: str, *, task_tool_calls: int = 0) -> StopReason | None:
        """Before a step: is the lease still ours, was the run cancelled, is
        there budget left? Raises on the first two; returns the stop reason
        (or None) for the third, which the graph turns into a partial answer.

        It only reads: the step it lets through writes (`emit`, `record_*`),
        which renews the lease, and `LeaseKeeper` renews it in between."""
        if self.keeper is not None:
            self.keeper.check()
        async with self.session() as s:
            progress = await AgentRunRepository(s).progress(self.run_id, self._token)
        if progress.cancel_requested:
            raise RunCancelled(self.run_id)
        usage = Usage(steps=progress.steps, dispatches=progress.dispatches,
                      tool_calls=progress.tool_calls, input_tokens=progress.input_tokens,
                      output_tokens=progress.output_tokens)
        return budget_stop(self.budget, usage, started_at=progress.started_at,
                           now=datetime.now(UTC), next_step=next_step,
                           task_tool_calls=task_tool_calls)

    async def emit(self, *events: RunEvent) -> None:
        async with self.session() as s:
            repo = AgentRunRepository(s)
            await repo.renew(self.run_id, self._token)
            for ev in events:
                await repo.append_event(self.run_id, ev)
            await s.commit()

    async def complete(self, messages: list[dict[str, object]],
                       tools: list[dict[str, object]], *, meta: CallMeta,
                       source: str, require_tool: bool = False) -> AgentResponse:
        """One model call for this run. The client is synchronous
        (fdi.modules.agents.ports); a thread keeps the lease keeper's heartbeat
        running while the model thinks. A call the model-call policy gives up
        on is written to the usage ledger as a `failed` row, then re-raised:
        the run fails exactly as it did before the row existed. The call
        runs on the model config this run pinned for its operation."""
        meta = self._pinned_meta(meta)
        try:
            return await asyncio.to_thread(self.agent_client.complete, messages, tools,
                                           meta=meta, require_tool=require_tool)
        except ModelCallFailed as exc:
            await self.record_failed_call(meta, exc, source=source)
            raise

    async def record_failed_call(self, meta: CallMeta, error: ModelCallFailed, *,
                                 source: str) -> None:
        """A `failed` ledger row for a call that returned nothing: no tokens
        (Azure bills no failed request), its attempts and `error_kind`. Best
        effort, and outside the lease: the caller is about to re-raise
        `error`, and a bookkeeping failure must not replace it."""
        meta = self._pinned_meta(meta)
        try:
            async with self.session() as s:
                await RegistryRepository(s).record_llm_call(
                    str(uuid.uuid4()), usage=error.usage(), meta=meta,
                    source=self._source(source),
                    correlation_id=self.correlation_id, api_job_id=self.api_job_id,
                    agent_run_id=self.run_id, user_id=self.user_id, error_kind=error.reason)
                await s.commit()
        except Exception as exc:  # noqa: BLE001 -- the model failure is what propagates
            log.warning("agent.failed_call_record_failed", run_id=self.run_id,
                        error=type(exc).__name__)

    async def record_model_step(self, usage: LlmCallUsage | None, *, step: int,
                                source: str, meta: CallMeta, count_step: bool = True,
                                agent: str | None = None) -> None:
        """Record one model call's spend in the LLM usage ledger against this
        run (and its API job), described by `meta`; count it against the
        budget -- as a step when `count_step` (a supervisor iteration); a
        specialist's calls are bounded by its own tool budget instead -- and
        tell the Invitee. One transaction."""
        meta = self._pinned_meta(meta)
        async with self.session() as s:
            repo = AgentRunRepository(s)
            await repo.renew(
                self.run_id, self._token, steps=1 if count_step else 0,
                input_tokens=usage.input_tokens if usage else 0,
                output_tokens=usage.output_tokens if usage else 0,
            )
            if usage is not None:
                await RegistryRepository(s).record_llm_call(
                    str(uuid.uuid4()), usage=usage, meta=meta, source=self._source(source),
                    correlation_id=self.correlation_id, api_job_id=self.api_job_id,
                    agent_run_id=self.run_id, user_id=self.user_id,
                )
            await repo.append_event(self.run_id, event(EventType.AGENT_STEP, step=step,
                                                       agent=agent))
            await s.commit()

    async def add_task(self, *, specialist: str, description: str,
                       dependencies: Sequence[str] = (), key: str | None = None) -> str:
        """A new Agent task in this run (a supervisor's plan), counted as one
        dispatch against the budget, and announced. `key` is the plan item it
        carries out (`plan.created`'s `task_keys`), so the activity block ticks
        that item; a retried step starts a new task under the same key."""
        async with self.session() as s:
            repo = AgentRunRepository(s)
            await repo.renew(self.run_id, self._token, dispatches=1)
            task = await repo.create_task(run_id=self.run_id, specialist=specialist,
                                          description=description, dependencies=dependencies)
            await repo.set_task_status(task.id, TaskStatus.RUNNING, attempt=True)
            await repo.append_event(self.run_id, task_started_event(
                task.id, specialist, description, key=key))
            await repo.append_event(self.run_id, event(
                EventType.AGENT_STARTED, agent=specialist, task_id=task.id))
            await s.commit()
            return task.id

    async def finish_task(self, task_id: str, status: TaskStatus, *,
                          error: str | None = None, truncated: bool = False) -> None:
        async with self.session() as s:
            repo = AgentRunRepository(s)
            await repo.renew(self.run_id, self._token)
            await repo.set_task_status(task_id, status, error=error,
                                       result_ref=f"agent_run:{self.run_id}")
            task = await repo.get_task(task_id)
            await repo.append_event(self.run_id, task_completed_event(
                task_id, status.value, specialist=task.specialist if task else None,
                description=task.description if task else None, error=error,
                truncated=truncated))
            await s.commit()

    async def invocation(self, step: int, tool_call_id: str) -> AgentToolInvocationRow | None:
        async with self.session() as s:
            return await AgentRunRepository(s).invocation(self.run_id, step, tool_call_id)

    async def invocations(self) -> list[AgentToolInvocationRow]:
        async with self.session() as s:
            return await AgentRunRepository(s).invocations(self.run_id)

    async def record_tool_call(self, row: AgentToolInvocationRow, *events: RunEvent) -> None:
        """Record one tool call, count it, and announce it -- one transaction.
        A call already recorded (a resumed step) is not counted twice."""
        async with self.session() as s:
            repo = AgentRunRepository(s)
            inserted = await repo.record_invocation(row)
            await repo.renew(self.run_id, self._token, tool_calls=1 if inserted else 0)
            if inserted:
                if row.task_id is not None:
                    await repo.set_task_status(row.task_id, TaskStatus.RUNNING,
                                               tool_calls_delta=1)
                for ev in events:
                    await repo.append_event(self.run_id, ev)
            await s.commit()

    async def task_tool_calls(self) -> int:
        if self.task_id is None:
            return 0
        async with self.session() as s:
            task = await AgentRunRepository(s).get_task(self.task_id)
            return 0 if task is None else task.tool_calls

    async def approval(self, *, tool_call_key: str, action: str,
                       arguments: Mapping[str, object], reason: str = "",
                       impact: str | None = None, tool: str | None = None,
                       agent: str | None = None, call_id: str | None = None,
                       task_id: str | None = None) -> AgentApprovalRow:
        """This tool call's Approval, requested (and announced) on first ask.
        The event carries what the inline card shows (UX4, #85): the action,
        why it is asked, its impact, and what the call would do."""
        async with self.session() as s:
            repo = AgentRunRepository(s)
            await repo.renew(self.run_id, self._token)
            existing = await repo.approvals(self.run_id)
            known = {a.tool_call_key for a in existing}
            row = await repo.request_approval(
                run_id=self.run_id, tool_call_key=tool_call_key, action=action,
                arguments_summary=approval_summary(arguments),
            )
            if tool_call_key not in known:
                await repo.append_event(self.run_id, event(
                    EventType.APPROVAL_REQUESTED, approval_id=row.id, action=action,
                    reason=bounded(reason, APPROVAL_TEXT_MAX_CHARS) or None,
                    impact=bounded(impact, APPROVAL_TEXT_MAX_CHARS),
                    summary=row.arguments_summary, tool=tool, agent=agent,
                    call_id=call_id, task_id=task_id or self.task_id))
            await s.commit()
            return row


def task_started_event(task_id: str, specialist: str, description: str, *,
                       key: str | None = None) -> RunEvent:
    """`task.started`: the task, the agent doing it and its bounded title
    (UX4, #85), and the plan item it carries out when there is one."""
    return event(EventType.TASK_STARTED, task_id=task_id, specialist=specialist,
                 agent=specialist, title=task_title(description), key=key)


def task_completed_event(task_id: str, status: str, *, specialist: str | None,
                         description: str | None, error: str | None = None,
                         truncated: bool = False) -> RunEvent:
    """`task.completed`: as `task.started`, plus how it ended -- and, O5,
    `truncated`: the budget forced it to finish."""
    return event(EventType.TASK_COMPLETED, task_id=task_id, status=status,
                 specialist=specialist, agent=specialist,
                 title=task_title(description) if description is not None else None,
                 error=bounded(error, ERROR_SUMMARY_MAX_CHARS),
                 truncated=truncated)
