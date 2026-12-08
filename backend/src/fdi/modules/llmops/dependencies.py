"""The prompt and model registry's request-scoped dependencies (ruling
R3.7): the process's registry, the usage ledger its test call writes
through (R21.1), and the model client that test call probes. Moved out of
`fdi.api.deps`.

Also the registry routes' shared request glue (moved out of the router in
Task 9, so evaluation's draft-eval routes reach it through llmops' public
API): the `{kind}` path parameter, a draft's lookup by name, and how the
gate's refusals map to HTTP."""

from typing import Annotated

from fastapi import Depends, HTTPException, Path, Request, status

from fdi.infrastructure.db.engine import SessionDep
from fdi.modules.llmops.models import ModelConfigRow, PromptVersionRow
from fdi.modules.llmops.ports import ModelProbe, UsageLedger, UsageLedgerFactory
from fdi.modules.llmops.repository import (
    DraftConflict,
    InvalidTransition,
    LlmRegistryRepository,
)
from fdi.modules.llmops.schemas import Kind
from fdi.modules.llmops.services.registry.gate import PROD_REFUSAL, GateRefused, NotAdmin
from fdi.modules.llmops.services.registry.resolver import LlmRegistry
from fdi.platform.config import Settings

KindPath = Annotated[Kind, Path(description="`prompt` or `model`")]
# What a registry route catches and maps to HTTP (`registry_refused`).
REGISTRY_REFUSALS = (NotAdmin, LookupError, GateRefused, InvalidTransition, DraftConflict)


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


def refuse_drafting_in_prod(settings: Settings) -> None:
    """409 `PROD_REFUSAL` in prod: drafting, evals, approval and discard are
    done on local and promoted (spec sec 5.8)."""
    if settings.env == "prod":
        raise HTTPException(status.HTTP_409_CONFLICT, PROD_REFUSAL)


def registry_refused(exc: Exception) -> HTTPException:
    """A registry refusal (`REGISTRY_REFUSALS`) as HTTP: `NotAdmin` 403,
    `GateRefused` / `InvalidTransition` / `DraftConflict` 409 with the reason,
    `LookupError` 404."""
    if isinstance(exc, NotAdmin):
        return HTTPException(status.HTTP_403_FORBIDDEN, str(exc))
    if isinstance(exc, GateRefused):
        return HTTPException(status.HTTP_409_CONFLICT, exc.reason)
    if isinstance(exc, (InvalidTransition, DraftConflict)):
        return HTTPException(status.HTTP_409_CONFLICT, str(exc))
    return HTTPException(status.HTTP_404_NOT_FOUND, str(exc).strip("'\""))


async def draft_of(session: SessionDep, kind: Kind,
                   name: str) -> PromptVersionRow | ModelConfigRow:
    """The draft of prompt `name` or of operation `name`'s model config;
    `LookupError` when there is none."""
    repo = LlmRegistryRepository(session)
    row: PromptVersionRow | ModelConfigRow | None = (
        await repo.draft_prompt(name) if kind == "prompt" else await repo.draft_model(name))
    if row is None:
        raise LookupError(f"no {kind} draft of {name!r}")
    return row
