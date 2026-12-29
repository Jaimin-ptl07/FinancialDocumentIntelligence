"""The legacy `ask` loop's tool registry + dispatcher: TOOL_SCHEMAS (the
OpenAI function-calling schema the LLM sees) and execute_tool (maps a tool
NAME + LLM-provided arguments to the real call, injecting
session/store/embedder/vector_store from an AgentContext).

One tool is left: `search`, served by the Retrieval service (S4). RT-8's
other six were retired (#64); the supervisor that answers `/ask` has its own
tools, `fdi.modules.agents.tools.registry`. A run queued before that may
still name a retired one: it gets the "unknown tool" error below, and
`extract_citations` still reads the results old runs stored.

The handler degrades to {"error": ...} rather than raising: unknown tool
name, invalid arguments (pydantic ValidationError), an unconfigured backend,
or any other exception."""

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import cast

import structlog
from pydantic import BaseModel, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.infrastructure.storage.artifact_store import ArtifactStore
from fdi.modules.documents.domain.semantic import SectionType
from fdi.modules.retrieval import (
    EmbeddingClient,
    RetrievalService,
    VectorStore,
    legacy_search,
)

log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class AgentContext:
    session: AsyncSession
    store: ArtifactStore
    embedder: EmbeddingClient | None
    vector_store: VectorStore | None
    # Costing feature (docs/superpowers/specs/2026-07-28-costing-feature-
    # design.md): threaded through to answer_question's llm_usage_event
    # rows so every call in one /ask request is traceable to it. Optional,
    # appended last -- every existing keyword-only AgentContext(...)
    # construction site is unaffected.
    correlation_id: str | None = None
    # The API job these calls are spent for, when there is one: what
    # GET /jobs/{job_id}/usage reads by, since correlation_id is caller-
    # supplied and cannot prove whose job a usage row belongs to.
    api_job_id: str | None = None


# --------------------------------------------------------------------------
# Argument models -- validation only (design spec decision 5). Kept
# field-name-adjacent to TOOL_SCHEMAS below, NOT derived from it (decision
# 6): the LLM-facing schema and the internal validation model serve
# different audiences and are hand-kept-in-sync, exercised by this file's
# integration test.
# --------------------------------------------------------------------------


class _SearchArgs(BaseModel):
    query: str
    k: int = 5
    section_type: SectionType | None = None
    doc_key: str | None = None
    version: int | None = None


# --------------------------------------------------------------------------
# Handlers. Each takes `args: BaseModel` (not its concrete subtype) and
# immediately casts -- keeps _DISPATCH's value type uniform and
# strict-mypy-clean with zero `type: ignore`, matching this codebase's
# cast()-over-ignore convention.
# --------------------------------------------------------------------------


async def _search(args: BaseModel, ctx: AgentContext) -> dict[str, object]:
    a = cast(_SearchArgs, args)
    if ctx.embedder is None or ctx.vector_store is None:
        return {"error": "search is unavailable: vector store not configured"}
    # S4: served by the Retrieval service's hybrid path. Each result keeps
    # its pre-S4 citation shape and gains a stable `evidence_id`.
    service = RetrievalService(
        session=ctx.session, store=ctx.store,
        embedder=ctx.embedder, vector_store=ctx.vector_store,
    )
    results = await legacy_search(
        service, session=ctx.session, query=a.query, k=a.k,
        section_type=a.section_type.value if a.section_type is not None else None,
        doc_key=a.doc_key, version=a.version,
    )
    return {"results": results}


_Handler = Callable[[BaseModel, AgentContext], Awaitable[dict[str, object]]]

_DISPATCH: dict[str, tuple[type[BaseModel], _Handler]] = {
    "search": (_SearchArgs, _search),
}


def validated_arguments(name: str, arguments: Mapping[str, object]) -> dict[str, object] | None:
    """The arguments as `execute_tool` will use them -- validated and with
    defaults filled -- or None when the name is unknown or they do not
    validate (the call then fails with `execute_tool`'s own error). What an
    Agent run's tool audit records (S6)."""
    entry = _DISPATCH.get(name)
    if entry is None:
        return None
    try:
        return entry[0].model_validate(dict(arguments)).model_dump(mode="json")
    except ValidationError:
        return None


async def execute_tool(
    name: str, arguments: Mapping[str, object], *, ctx: AgentContext
) -> dict[str, object]:
    entry = _DISPATCH.get(name)
    if entry is None:
        return {"error": f"unknown tool {name!r}"}
    args_model, handler = entry
    try:
        args = args_model.model_validate(dict(arguments))
    except ValidationError as exc:
        return {"error": f"invalid arguments for {name!r}: {exc}"}
    try:
        return await handler(args, ctx)
    except Exception as exc:  # noqa: BLE001 -- deliberate, design spec decision 9
        log.warning("agent_tool.failed", tool=name, error=repr(exc))
        return {"error": f"tool {name!r} failed: {exc!r}"}


# Names/descriptions/parameters MUST match the Args models above
# field-for-field -- the integration test checks this by calling execute_tool
# with arguments shaped exactly like each schema declares.
TOOL_SCHEMAS: list[dict[str, object]] = [
    {
        "type": "function",
        "function": {
            "name": "search",
            "description": (
                "Semantic + keyword search across ALL ingested financial "
                "documents. Returns the best-matching passages with "
                "citations (doc_id, doc_key, version, heading, page). Use "
                "this first for any question about document CONTENT that "
                "is not a specific numeric line item."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Natural-language search text."},
                    "k": {"type": "integer", "description": "Max results.", "default": 5},
                    "section_type": {
                        "type": "string",
                        "enum": [t.value for t in SectionType],
                        "description": "Optional: restrict to one statement type.",
                    },
                    "doc_key": {
                        "type": "string",
                        "description": "Optional: restrict to one filing family.",
                    },
                    "version": {
                        "type": "integer",
                        "description": "Optional: restrict to one version (needs doc_key).",
                    },
                },
                "required": ["query"],
            },
        },
    },
]
