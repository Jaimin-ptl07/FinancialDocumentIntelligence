"""The agent runtime's request-scoped dependencies (ruling R3.7): the run
budget, the graph catalogue, the run-event notifier and the model client,
all built in lifespan. Moved out of `fdi.api.deps`."""

from typing import Annotated

from fastapi import Depends, Request

from fdi.modules.agents.domain.runtime import Budget
from fdi.modules.agents.ports import AgentClient
from fdi.modules.agents.runtime.specs import GraphSpec


def get_agent_budget(request: Request) -> Budget:
    """Configuration's Agent run budget (S6): each run snapshots its own."""
    budget: Budget = request.app.state.agent_budget
    return budget


def get_agent_graphs(request: Request) -> dict[str, GraphSpec]:
    graphs: dict[str, GraphSpec] = request.app.state.agent_graphs
    return graphs


def get_run_event_notifier(request: Request) -> object | None:
    """The Postgres LISTEN fan-out SSE streams wait on, or None (poll only)."""
    return getattr(request.app.state, "run_event_notifier", None)


def get_agent_client(request: Request) -> AgentClient | None:
    agent_client: AgentClient | None = request.app.state.agent_client
    return agent_client


AgentBudgetDep = Annotated[Budget, Depends(get_agent_budget)]
AgentGraphsDep = Annotated[dict[str, GraphSpec], Depends(get_agent_graphs)]
RunEventNotifierDep = Annotated[object | None, Depends(get_run_event_notifier)]
AgentClientDep = Annotated[AgentClient | None, Depends(get_agent_client)]
