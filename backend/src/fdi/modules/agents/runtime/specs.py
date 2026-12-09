"""What one kind of Agent run looks like, as the runtime sees it (S6): the
lifecycle's errors, the graph-spec contract (`GraphSpec`, `RunOutcome`,
`ConversationReply`) and everything an executing run may need (`RuntimeDeps`).

Cut out of `fdi.modules.agents.runtime.runs` along its "graph specs" section; the
per-execution context is `fdi.modules.agents.runtime.execution`."""

from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final, Protocol

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import StateGraph
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from fdi.infrastructure.storage.artifact_store import ArtifactStore
from fdi.modules.agents.domain.runtime import Budget, RunStatus, StopReason
from fdi.modules.agents.models import AgentRunRow
from fdi.modules.agents.ports import AgentClient
from fdi.modules.extraction import ExtractorClient
from fdi.modules.llmops import LlmRegistry, PinnedVersions
from fdi.modules.llmops.domain.run_quality import Score
from fdi.modules.retrieval import EmbeddingClient, GraphStore, VectorStore
from fdi.shared.llm.call import Prompt

if TYPE_CHECKING:
    from fdi.modules.agents.runtime.execution import RunContext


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
# them; S6 registers one (`ask`, fdi.modules.research.graphs), S7/S8 add the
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
    # (`fdi.modules.agents.infrastructure.langfuse_api.score_sink`); None when Langfuse is off.
    # Called after the run's commit, off the event loop; it never raises.
    score_sink: Callable[[str, Sequence[Score]], None] | None = None
    # Registry R2 (#118): what a run pins its prompt and model versions from
    # at claim; None runs on `code_versions(prompts)`.
    registry: LlmRegistry | None = None
