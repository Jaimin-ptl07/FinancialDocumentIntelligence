"""agents: the generic agent runtime (S6, ADR-0008/0009/0010) and Conversations (S7,
ADR-0011). The runtime runs one Invitee request as an Agent run -- submit with its
outbox row, claim under a lease, execute a graph from its LangGraph checkpoint,
cancel, Approvals, resume, Run events -- and bounds it (budget, cancellation, lease)
itself; the model-call seam (`AgentClient`) and its Azure adapter, the checkpointer,
the tool registry and the generic retrieval/analytics tools, the RT-8 `/ask` tool
loop, the operator's alerts, retention and spend views, the run API and its SSE
stream. Conversations are the message threads runs answer into. Its pure domain
(the run model and budget, model responses and citations, plans, Claims and their
verification, the answer policy, conversation paging) is in `domain/`.

The public API of this module: what other modules use, and nothing more -- today
research's supervisor, graphs, specialist tools, sessions, reports and conversations,
and evaluation's `llm_eval` job, which build on the runtime. Never ORM models, never
routers (the composition root imports the routers directly), never the adapters
(`infrastructure/`: the composition roots build the Azure client, the checkpointer,
the Run-event notifier and the Langfuse score sink) -- except `RunEventNotifier` as a
type: research's Conversation event stream checks whether the notifier its
dependency gave it can wake it (Task 17). Research's routes also use the request
dependencies (`AgentBudgetDep` .. `RunEventNotifierDep`) and `/ask`'s `AskRequest`.
The pure domain is public through `fdi.modules.agents.domain`.

The names load on first use (PEP 562, the default template since R12.1), not when
the package is imported. Importing any `fdi.modules.agents.domain` module runs this
`__init__` first; loading the runtime eagerly would make every pure domain import pull
in sqlalchemy, langgraph and every lower module's services. Two lower modules read
agents' models (Option 1): usage's repository (the spend views join each ledger row to
its Agent run) and audit's repositories (the audit backfill reads runs, Approvals and
Conversations); loading this package eagerly from there would cycle.

`Args` is the tool registry's argument base model, `_Args` in
`fdi.modules.agents.tools.registry` (research's tools subclass it); it is exported
under a public name, so `_EXPORTS` maps it as "module:attribute".
"""

from importlib import import_module
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    # The model-call seam, the runtime (the run service, its graph-spec contract and
    # errors, the per-execution context and node wrapper), the toolboxes and RT-8's
    # exhausted answer, the tool registry, the repositories research reads and
    # writes runs and Conversations through, and the prompts' data fence.
    # The request dependencies, the /ask request body and the Run-event notifier's
    # type research's routes use (Task 17).
    from fdi.modules.agents.dependencies import (
        AgentBudgetDep,
        AgentClientDep,
        AgentGraphsDep,
        RunEventNotifierDep,
    )
    from fdi.modules.agents.infrastructure.notify import RunEventNotifier
    from fdi.modules.agents.ports import AgentClient
    from fdi.modules.agents.prompts import as_data
    from fdi.modules.agents.repositories.conversations import (
        ConversationPage,
        ConversationRepository,
    )
    from fdi.modules.agents.repositories.runs import AgentRunRepository
    from fdi.modules.agents.runtime.ask import exhausted_answer
    from fdi.modules.agents.runtime.execution import RunContext, traced_node
    from fdi.modules.agents.runtime.runs import AgentRunService, Submitted
    from fdi.modules.agents.runtime.specs import (
        ConversationReply,
        GraphSpec,
        RunCancelled,
        RunNotFound,
        RunOutcome,
        RunRejected,
    )
    from fdi.modules.agents.runtime.toolbox import ToolBox, retrieval_toolbox
    from fdi.modules.agents.schemas import AskRequest
    from fdi.modules.agents.tools.analytics import analytics_tools
    from fdi.modules.agents.tools.registry import (
        ANALYTICS,
        COMPARISON,
        EXTRACTION,
        REPORTING,
        RESEARCH,
        VERIFICATION,
        Gate,
        RegisteredTool,
        ToolEnv,
        ToolOutcome,
        ToolRegistry,
        ToolResult,
        consequential_reason,
        research_registry,
    )
    from fdi.modules.agents.tools.registry import _Args as Args

_EXPORTS: dict[str, str] = {
    "AgentBudgetDep": "fdi.modules.agents.dependencies",
    "AgentClientDep": "fdi.modules.agents.dependencies",
    "AgentGraphsDep": "fdi.modules.agents.dependencies",
    "RunEventNotifierDep": "fdi.modules.agents.dependencies",
    "RunEventNotifier": "fdi.modules.agents.infrastructure.notify",
    "AgentClient": "fdi.modules.agents.ports",
    "as_data": "fdi.modules.agents.prompts",
    "ConversationPage": "fdi.modules.agents.repositories.conversations",
    "ConversationRepository": "fdi.modules.agents.repositories.conversations",
    "AgentRunRepository": "fdi.modules.agents.repositories.runs",
    "exhausted_answer": "fdi.modules.agents.runtime.ask",
    "RunContext": "fdi.modules.agents.runtime.execution",
    "traced_node": "fdi.modules.agents.runtime.execution",
    "AgentRunService": "fdi.modules.agents.runtime.runs",
    "Submitted": "fdi.modules.agents.runtime.runs",
    "ConversationReply": "fdi.modules.agents.runtime.specs",
    "GraphSpec": "fdi.modules.agents.runtime.specs",
    "RunCancelled": "fdi.modules.agents.runtime.specs",
    "RunNotFound": "fdi.modules.agents.runtime.specs",
    "RunOutcome": "fdi.modules.agents.runtime.specs",
    "RunRejected": "fdi.modules.agents.runtime.specs",
    "ToolBox": "fdi.modules.agents.runtime.toolbox",
    "retrieval_toolbox": "fdi.modules.agents.runtime.toolbox",
    "AskRequest": "fdi.modules.agents.schemas",
    "analytics_tools": "fdi.modules.agents.tools.analytics",
    "ANALYTICS": "fdi.modules.agents.tools.registry",
    "COMPARISON": "fdi.modules.agents.tools.registry",
    "EXTRACTION": "fdi.modules.agents.tools.registry",
    "REPORTING": "fdi.modules.agents.tools.registry",
    "RESEARCH": "fdi.modules.agents.tools.registry",
    "VERIFICATION": "fdi.modules.agents.tools.registry",
    "Gate": "fdi.modules.agents.tools.registry",
    "RegisteredTool": "fdi.modules.agents.tools.registry",
    "ToolEnv": "fdi.modules.agents.tools.registry",
    "ToolOutcome": "fdi.modules.agents.tools.registry",
    "ToolRegistry": "fdi.modules.agents.tools.registry",
    "ToolResult": "fdi.modules.agents.tools.registry",
    "consequential_reason": "fdi.modules.agents.tools.registry",
    "research_registry": "fdi.modules.agents.tools.registry",
    "Args": "fdi.modules.agents.tools.registry:_Args",
}


def __getattr__(name: str) -> object:
    target = _EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module, _, attribute = target.partition(":")
    value = getattr(import_module(module), attribute or name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    """The public names even before first use (`dir()` would otherwise miss them)."""
    return sorted(set(globals()) | set(__all__))


__all__ = [
    # request dependencies, the /ask request body and the Run-event notifier's type
    "AgentBudgetDep",
    "AgentClientDep",
    "AgentGraphsDep",
    "AskRequest",
    "RunEventNotifier",
    "RunEventNotifierDep",
    # the model-call seam
    "AgentClient",
    # the runtime
    "AgentRunService",
    "ConversationReply",
    "GraphSpec",
    "RunCancelled",
    "RunContext",
    "RunNotFound",
    "RunOutcome",
    "RunRejected",
    "Submitted",
    "traced_node",
    # toolboxes and RT-8's loop
    "ToolBox",
    "exhausted_answer",
    "retrieval_toolbox",
    # the tool registry and the generic tools
    "ANALYTICS",
    "COMPARISON",
    "EXTRACTION",
    "REPORTING",
    "RESEARCH",
    "VERIFICATION",
    "Args",
    "Gate",
    "RegisteredTool",
    "ToolEnv",
    "ToolOutcome",
    "ToolRegistry",
    "ToolResult",
    "analytics_tools",
    "consequential_reason",
    "research_registry",
    # repositories
    "AgentRunRepository",
    "ConversationPage",
    "ConversationRepository",
    # prompts
    "as_data",
]
