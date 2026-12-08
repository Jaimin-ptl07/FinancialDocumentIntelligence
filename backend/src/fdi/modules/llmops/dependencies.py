"""The prompt and model registry's request-scoped dependencies (ruling
R3.7): the process's registry, the usage ledger its test call writes
through (R21.1), and the model client that test call probes. Moved out of
`fdi.api.deps`."""

from typing import Annotated

from fastapi import Depends, Request

from fdi.infrastructure.db.engine import SessionDep
from fdi.modules.llmops.ports import ModelProbe, UsageLedger, UsageLedgerFactory
from fdi.modules.llmops.services.registry.resolver import LlmRegistry


def get_llm_registry(request: Request) -> LlmRegistry | None:
    """The process's prompt and model resolver (registry R5), or None in an
    app built without one (the in-code prompts and the client's model)."""
    registry = getattr(request.app.state, "llm_registry", None)
    return registry if isinstance(registry, LlmRegistry) else None


def get_usage_ledger(request: Request, session: SessionDep) -> UsageLedger:
    """The usage ledger (R21.1), bound to THIS request's session so a row it
    writes commits with the route's other writes. The composition root sets
    `app.state.usage_ledger` (usage's `UsageRepository`)."""
    factory: UsageLedgerFactory = request.app.state.usage_ledger
    return factory(session)


def get_model_probe(request: Request) -> ModelProbe | None:
    """The process's model client as the registry's test call sees it: a
    `ModelProbe`, `app.state.model_probe`, which the composition root sets to
    the agent client (R23.1). None when no Azure OpenAI client is configured.
    Tests override this function (`dependency_overrides[get_model_probe]`)."""
    probe: ModelProbe | None = request.app.state.model_probe
    return probe


LlmRegistryDep = Annotated[LlmRegistry | None, Depends(get_llm_registry)]
UsageLedgerDep = Annotated[UsageLedger, Depends(get_usage_ledger)]
ModelProbeDep = Annotated[ModelProbe | None, Depends(get_model_probe)]
