"""What a step leaves behind when its Report was deleted while it worked (E2 spec §10, F20).

The deletion removes the stored results and the search entries, then the rows, and once
that has committed the results and entries again. So whatever a step stored before the
commit is removed by the deletion. A step that stores something after it finds no row to
end, and removes it here.

It can only be this Report's: an id is never given twice, so the same PDF uploaded again is
another Report, with other results and entries."""

from collections.abc import Awaitable, Callable, Mapping

import structlog
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from fdi.infrastructure.storage.artifact_store import ArtifactStore
from fdi.modules.documents.domain.keys import artifact_prefix
from fdi.modules.documents.pipeline.stage import Stage
from fdi.modules.documents.repositories.registry import RegistryRepository

log = structlog.get_logger(__name__)


async def remove_leavings(
    stage: Stage, doc_id: str, *, session_factory: async_sessionmaker[AsyncSession],
    store: ArtifactStore, services: Mapping[str, object],
) -> None:
    """Call it when a step has lost its lease. Nothing if the Report is still there: then
    another worker has the step, and may be using the same files. It never raises."""
    forget: Callable[[str, Mapping[str, object]], Awaitable[None]] | None = getattr(
        stage, "forget", None)
    try:
        async with session_factory() as s:
            if await RegistryRepository(s).get_document(doc_id) is not None:
                return
        try:
            await store.delete_prefix(artifact_prefix(doc_id))
        finally:
            if forget is not None:
                await forget(doc_id, services)
    except Exception as exc:  # noqa: BLE001 -- the step is over either way
        log.warning("step.leavings_may_be_left", doc_id=doc_id, stage=stage.name,
                    error=repr(exc))
