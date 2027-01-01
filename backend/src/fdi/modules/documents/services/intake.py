"""Document intake: checksum, dedup, version, store, register. Spec §3.3.

Flow: checksum the bytes -> dedup on an existing row with the same checksum
(idempotent, no re-store) -> content-address the blob at
`documents/{checksum}.pdf` -> allocate the next version for `doc_key` -> create
the row. Storing the PDF and creating its row happen under a lock on the
checksum, and so does deleting the PDF once its Report is gone
(`delete_source`): of two identical uploads the second finds the first one's
row, and no upload loses its PDF to the deletion of an earlier Report. Should
two still race, on the DB's `UNIQUE(checksum)` (§3.4), the loser's `create`
raises `IntegrityError`, and it re-reads and returns the winner's row.
"""

import uuid
from collections.abc import Awaitable, Callable

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from fdi.infrastructure.storage.artifact_store import ArtifactStore
from fdi.modules.documents.models import Document
from fdi.modules.documents.repositories.documents import DocumentRepository
from fdi.shared.hashing import sha256_hex


def document_key(checksum: str) -> str:
    return f"documents/{checksum}.pdf"


async def intake_document(
    *,
    pdf: bytes,
    filename: str,
    doc_key: str,
    content_type: str,
    session_factory: async_sessionmaker[AsyncSession],
    store: ArtifactStore,
    on_created: Callable[[AsyncSession, Document], Awaitable[None]] | None = None,
) -> Document:
    """The Document for `pdf`: the existing row when these bytes were
    uploaded before, else a new version of `doc_key`.

    `on_created(session, doc)` runs only for a NEW row, inside the
    transaction that creates it -- so whatever it records (an Audit event)
    commits with the row or not at all."""
    checksum = sha256_hex(pdf)

    async with session_factory() as s:
        existing = await DocumentRepository(s).get_by_checksum(checksum)
        if existing is not None:
            return existing

    async with session_factory() as s:
        repo = DocumentRepository(s)
        await repo.lock_source(checksum)
        existing = await repo.get_by_checksum(checksum)
        if existing is not None:
            return existing
        await store.put_bytes(document_key(checksum), pdf, content_type)
        version = await repo.next_version(doc_key)
        try:
            doc = await repo.create(
                id=str(uuid.uuid4()),
                checksum=checksum,
                filename=filename,
                byte_size=len(pdf),
                content_type=content_type,
                doc_key=doc_key,
                version=version,
            )
            if on_created is not None:
                await on_created(s, doc)
            await s.commit()
        except IntegrityError:
            # Lost the UNIQUE(checksum) race to a concurrent identical upload.
            await s.rollback()
            async with session_factory() as s2:
                winner = await DocumentRepository(s2).get_by_checksum(checksum)
                if winner is None:
                    raise RuntimeError(
                        f"IntegrityError on checksum {checksum!r} but no row exists "
                        "for it after rollback -- the race was not a checksum collision"
                    ) from None
                return winner
        return doc


async def delete_source(s: AsyncSession, store: ArtifactStore, checksum: str) -> None:
    """Delete the PDF of a Report whose deletion has committed, unless it was uploaded
    again since. Nothing but a `document` row with this checksum, of which there is at most
    one, refers to the file. The caller ends the transaction, which lets go of the lock."""
    repo = DocumentRepository(s)
    await repo.lock_source(checksum)
    if await repo.get_by_checksum(checksum) is None:
        await store.delete(document_key(checksum))
