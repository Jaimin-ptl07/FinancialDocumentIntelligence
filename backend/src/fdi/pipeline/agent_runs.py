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
budget (`fdi.core.agent_runtime.budget_stop`) and cancellation are checked by
`RunContext.guard` before every model step and every tool call; a
consequential tool call pauses for an Approval; every write is conditional on
the lease this worker holds, so a worker that lost its run stops cold.
"""

import asyncio
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Final, Protocol

import structlog
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import StateGraph
from langgraph.types import Command
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from fdi.core import run_quality
from fdi.core.agent import AgentResponse
from fdi.core.agent_runtime import (
    APPROVAL_NOTE_MAX_CHARS,
    APPROVAL_TEXT_MAX_CHARS,
    ERROR_SUMMARY_MAX_CHARS,
    TERMINAL_RUN_STATUSES,
    ApprovalStatus,
    Budget,
    EventType,
    RunEvent,
    RunStatus,
    StopReason,
    TaskStatus,
    Usage,
    approval_note,
    approval_summary,
    bounded,
    budget_stop,
    event,
    run_finished_event,
    task_title,
)
from fdi.core.llm_call import CallMeta, Prompt
from fdi.core.pricing import LlmCallUsage
from fdi.core.run_quality import Score
from fdi.pipeline.agent import AgentClient
from fdi.pipeline.agent_tools import AgentContext
from fdi.pipeline.embeddings import EmbeddingClient
from fdi.pipeline.extractor import ExtractorClient
from fdi.pipeline.graphstore import GraphStore
from fdi.pipeline.leases import LeaseKeeper, renewal_interval
from fdi.pipeline.llm_registry import LlmRegistry, Overrides, PinnedVersions
from fdi.pipeline.outbox import TOPIC_AGENT_RUN, StaleSweeperRegistry, agent_run_message
from fdi.pipeline.spend import SpendCap, admit_spend
from fdi.pipeline.usage import EVAL_SOURCE_PREFIX
from fdi.pipeline.vectorstore import VectorStore
from fdi.platform.db.agent_repository import AgentRunRepository
from fdi.platform.db.conversation_repository import ConversationRepository
from fdi.platform.db.job_repository import LeaseLost, OutboxRepository
from fdi.platform.db.models import AgentApprovalRow, AgentRunRow, AgentToolInvocationRow
from fdi.platform.db.repository import JobRepository, RegistryRepository
from fdi.platform.model_policy import (
    ModelCallFailed,
    RetryBudget,
    bind_retry_budget,
    current_retry_budget,
    reset_retry_budget,
)
from fdi.platform.obs import tracing
from fdi.platform.storage.artifact_store import ArtifactStore

log = structlog.get_logger(__name__)


# The one API job kind whose runs may carry `llm_overrides` (registry R4 adds
# the kind; spec sec 2: no other path serves a draft).
LLM_EVAL_JOB: Final = "llm_eval"
# An `llm_eval` job's runs bill the ledger under `eval_<source>`
# (`fdi.pipeline.usage.EVAL_SOURCE_PREFIX`), so eval spend is never read as
# product spend -- and, being owned by the admin who started the eval, still
# counts against their daily cap. They are also READ-ONLY: every write tool
# refuses, and the supervisor records no Research session (spec sec 2).


def code_versions(prompts: Sequence[Prompt]) -> PinnedVersions:
    """The pin of a runtime without a registry: the in-code prompts
    (`prompts`, the composed catalogue), and no model config, so every client
    calls its own deployment -- exactly as before the registry existed."""
    return PinnedVersions(prompts={p.name: p for p in prompts}, models={},
                          source="code_fallback")


# Each step's checkpoint is written BEFORE the next step starts (LangGraph's
# default, "async", overlaps them): a worker killed mid-run then loses at most
# the step it was in, never one it finished. One small write per step.
DURABILITY: Final = "sync"


class RunCancelled(Exception):
    """The Invitee cancelled the run; stop before the next write."""


class RunRejected(Exception):
    """A request the lifecycle refuses; its message is what the caller reads."""


class RunNotFound(RunRejected):
    pass


class RunConflict(RunRejected):
    """The run is not in a state that allows the request (409)."""


# --------------------------------------------------------------------------
# Graph specs: what one kind of run looks like. The runtime is generic over
# them; S6 registers one (`ask`, fdi.pipeline.agent_graphs), S7/S8 add the
# supervisor and the specialists.
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class ConversationReply:
    """The assistant message a run in a Conversation leaves behind (S7)."""

    kind: str  # answer | clarification | refusal
    text: str
    claims: Sequence[Mapping[str, object]] = ()
    not_verified: Sequence[Mapping[str, object]] = ()
    citations: Sequence[Mapping[str, object]] = ()
    scope: Mapping[str, object] | None = None


@dataclass(frozen=True)
class RunOutcome:
    """What a finished graph amounts to: the run's status and result, and --
    for a run behind an API job -- the body that job serves; for a run in a
    Conversation, the message it answers with; and the prompt/model versions
    it was made with."""

    status: RunStatus
    result: Mapping[str, object]
    stop_reason: StopReason | None = None
    job_result: object = None
    citations: int = 0
    reply: ConversationReply | None = None
    versions: Mapping[str, object] | None = None
    # O5 (#106): per Agent task id, what its last turn did -- `truncated`
    # (the budget forced it to finish) and `json_dropped` (its findings were
    # not one JSON object). Read into the run's quality scores.
    task_flags: Mapping[str, Mapping[str, bool]] | None = None


class GraphSpec(Protocol):
    name: str

    def budget(self, base: Budget, params: Mapping[str, object]) -> Budget: ...

    def tasks(self, request: str) -> Sequence[tuple[str, str]]:
        """(specialist, description) of the Agent tasks created at submit."""
        ...

    def build(self, ctx: "RunContext") -> StateGraph: ...  # type: ignore[type-arg]

    def initial_state(self, run: AgentRunRow) -> dict[str, object]: ...

    async def outcome(
        self, ctx: "RunContext", final: Mapping[str, object]
    ) -> RunOutcome: ...


@dataclass(frozen=True)
class RuntimeDeps:
    """Everything an executing run may need. Clients are optional exactly as
    on the API: an unconfigured one fails the run that needs it."""

    session_factory: "async_sessionmaker[AsyncSession]"
    store: ArtifactStore
    checkpointer: Callable[[], AbstractAsyncContextManager[BaseCheckpointSaver]]  # type: ignore[type-arg]
    agent_client: AgentClient | None
    # R3.3: the prompt catalogue (`fdi.workers.composition.ALL_PROMPTS`), the
    # in-code prompts a run pins when there is no registry (`code_versions`).
    prompts: Sequence[Prompt]
    embedder: EmbeddingClient | None = None
    vector_store: VectorStore | None = None
    graph_store: GraphStore | None = None
    entity_threshold: float = 0.85
    lease_seconds: int = 120
    graphs: Mapping[str, GraphSpec] = field(default_factory=dict)
    # S8: the Extraction agent runs S3's engine in the run itself.
    extractor: ExtractorClient | None = None
    extraction_approval_cells: int = 20
    # O5 (#106): pushes a finished run's quality scores to its Langfuse trace
    # (`fdi.platform.obs.langfuse_api.score_sink`); None when Langfuse is off.
    # Called after the run's commit, off the event loop; it never raises.
    score_sink: Callable[[str, Sequence[Score]], None] | None = None
    # Registry R2 (#118): what a run pins its prompt and model versions from
    # at claim; None runs on `code_versions(prompts)`.
    registry: LlmRegistry | None = None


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
        (or None) for the third, which the graph turns into a partial answer."""
        if self.keeper is not None:
            self.keeper.check()
        async with self.session() as s:
            progress = await AgentRunRepository(s).renew(self.run_id, self._token)
            await s.commit()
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
        (fdi.pipeline.agent); a thread keeps the lease keeper's heartbeat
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


# --------------------------------------------------------------------------
# The service.
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Submitted:
    run_id: str
    outbox_id: str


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
            job_kind: str | None = None
            if run.api_job_id:
                jobs = JobRepository(s)
                job = await jobs.get(run.api_job_id)
                job_kind = job.kind if job is not None else None
                await jobs.mark_running(run.api_job_id)
            pin_error: str | None = None
            try:
                pinned = await self._pin(s, run, job_kind)
            except RunRejected as exc:
                pinned, pin_error = code_versions(self._deps.prompts), str(exc)
            await s.commit()

        log.info("agent_run.claimed", run_id=run_id, dispatch_version=dispatch_version,
                 resumed=claim.resumed, graph=run.graph)
        if pin_error is not None:
            await self._finish_failed(run, token, task_id, pin_error)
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
                ctx = RunContext(deps, run, token, task_id, keeper, pinned=pinned,
                                 eval_run=job_kind == LLM_EVAL_JOB)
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

    async def _pin(self, session: AsyncSession, run: AgentRunRow,
                   job_kind: str | None) -> PinnedVersions:
        """The versions this run uses for its whole life (spec sec 5.2),
        resolved in the claim's transaction and stored on it.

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
                except Exception as exc:  # noqa: BLE001 -- a DB error must not escape the claim
                    raise RunRejected(
                        "the prompt and model registry could not be read for llm_overrides: "
                        f"{type(exc).__name__}: {exc}") from exc
        if pinned is None:
            pinned = (code_versions(self._deps.prompts) if registry is None
                      else await registry.pin())
        run.versions = {**pinned.as_record(), "graph": run.graph}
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
    """The run's quality scores (O5, `fdi.core.run_quality`), from its result,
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
    """A pin stored at claim (`PinnedVersions.as_record()`); a run finished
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
_sweep_log = structlog.get_logger("fdi.pipeline.outbox")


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
