"""The pre-S4 search surfaces (`POST /retrieve`, `/retrieve/vector`,
`/retrieve/keyword` and the `/ask` `search` tool), served by the Retrieval
service's hybrid path with their original semantics.

Cut out of `fdi.modules.retrieval.services.unified` (restructure Task 14); the
bodies are verbatim.
"""

from __future__ import annotations

from pydantic import (
    ValidationError,
)
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.modules.documents import DocumentRepository
from fdi.modules.documents.domain.semantic import SectionType
from fdi.modules.facts.domain.evidence import (
    RetrievalPath,
    legacy_hit,
)
from fdi.modules.retrieval.services.evidence import _MAX_K, Channel, RetrievalRequest, Scope
from fdi.modules.retrieval.services.unified import RetrievalService

# ---------------------------------------------------------------------------
# Compatibility: the pre-S4 search surfaces, served by the service
# ---------------------------------------------------------------------------


class RetrievalUnavailable(RuntimeError):
    """A pre-S4 search surface asked for the hybrid path and it degraded.
    Those surfaces always raised on a store failure (their routes answer 500,
    the `/ask` tool reports an error); they keep doing so rather than
    returning a confident empty list."""


_SECTION_TYPE_VALUES = frozenset(t.value for t in SectionType)


async def legacy_search(
    service: RetrievalService,
    *,
    session: AsyncSession,
    query: str,
    k: int,
    section_type: str | None = None,
    doc_key: str | None = None,
    version: int | None = None,
    channels: tuple[Channel, ...] = ("dense", "bm25"),
) -> list[dict[str, object]]:
    """`POST /retrieve`, `/retrieve/vector`, `/retrieve/keyword` and the
    `/ask` `search` tool, through the service's hybrid path with their
    original semantics: every version of a `doc_key` unless `version` names
    one, no filter at all when none is given, an unknown section type or
    doc_key matches nothing. Returns their original citation-shaped hits,
    plus `evidence_id`/`basis`/`kind`."""
    if not query.strip() or k < 1:
        return []
    k = min(k, _MAX_K)
    if section_type is not None and section_type not in _SECTION_TYPE_VALUES:
        return []
    section_types = (SectionType(section_type),) if section_type is not None else ()
    try:
        if doc_key is not None:
            scope = Scope(doc_keys=(doc_key,), version=version, all_versions=True,
                          section_types=section_types)
        elif version is not None:
            ids = await DocumentRepository(session).ids_for(doc_key=None, version=version)
            if not ids:
                return []
            scope = Scope(doc_ids=tuple(ids[:1000]), all_versions=True,
                          section_types=section_types)
        else:
            scope = Scope(all_versions=True, section_types=section_types)
        request = RetrievalRequest(
            query=query, scope=scope, paths=(RetrievalPath.HYBRID,), k=k, channels=channels,
        )
    except ValidationError:
        # A filter value no Report can carry (an over-long doc_key, a
        # version below 1) matched nothing before S4; it still does.
        return []
    package = await service.retrieve(request)
    outcome = package.path(RetrievalPath.HYBRID.value)
    if outcome is not None and outcome.status == "degraded":
        raise RetrievalUnavailable(outcome.reason or "hybrid retrieval degraded")
    return [legacy_hit(e) for e in package.evidence]
