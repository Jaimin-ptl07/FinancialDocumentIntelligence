"""Companies' request-scoped dependencies (ruling R3.7): what a Report's
erase hooks read, and the entity-resolution threshold. The HTTP glue
companies' and research's routers share (R11.3) -- `refused` and the response
mappers -- is in `presenters` (R11.5)."""

from collections.abc import AsyncIterator, Mapping
from typing import Annotated, Final

from fastapi import Depends, Form, HTTPException, Request

from fdi.infrastructure.db.engine import SessionFactoryDep
from fdi.modules.documents import BatchRefused, NoSuchBatch, check_batch_open
from fdi.modules.identity import CurrentUserDep, require_admin

# An upload holds a database connection while its file goes to MinIO, and everyday uploads
# are kept few by their daily limit. Those into a Batch have none, so each API process takes
# so many at a time, of the 15 connections its pool has; the others wait without one.
BATCH_UPLOADS_AT_ONCE: Final = 4


def get_erase_services(request: Request) -> Mapping[str, object]:
    """The clients a Report's erase hooks read (R3.4), keyed by name: the
    erase routes pass this through instead of naming another module's
    store. `vector_store` is None when Milvus is unconfigured.

    It reads `app.state.vector_store` itself -- the same read retrieval's
    `get_vector_store` makes -- because companies sits below retrieval in
    the module order and so names nothing of it."""
    vector_store: object | None = request.app.state.vector_store
    return {"vector_store": vector_store}


def get_entity_threshold(request: Request) -> float:
    threshold: float = request.app.state.entity_threshold
    return threshold


async def admit_batch_upload(
    request: Request, session_factory: SessionFactoryDep, user_id: CurrentUserDep,
    batch_id: Annotated[str | None, Form()] = None,
) -> AsyncIterator[str | None]:
    """The Batch to upload into, if any: 403 unless the caller is an admin, 404 if there is
    no such Batch and 409 if it has finished. The upload then has its place among those of
    this process until the request ends."""
    if batch_id is None:
        yield None
        return
    async with session_factory() as s:  # its connection is given back before the upload
        await require_admin(s, user_id)
        try:
            await check_batch_open(s, batch_id)
        except NoSuchBatch as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except BatchRefused as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
    async with request.app.state.batch_uploads:
        yield batch_id


BatchUploadDep = Annotated[str | None, Depends(admit_batch_upload)]
EraseServicesDep = Annotated[Mapping[str, object], Depends(get_erase_services)]
EntityThresholdDep = Annotated[float, Depends(get_entity_threshold)]
