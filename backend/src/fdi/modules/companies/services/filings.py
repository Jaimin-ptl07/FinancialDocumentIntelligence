"""A Company's filings: uploading a Report into it, and erasing one (UX2, #83).

Uploading INTO a Company wraps the one intake path (`intake_document`, the
same as the legacy `POST /documents`) rather than repeating it: checksum,
dedup, content-addressed store, next version of a `doc_key`. What it adds is
which `doc_key` (that of the Report it `replaces`, whose next version it
becomes, S2.6; else its own -- and then a Fiscal year another Report already
holds is refused with `ReportExists`, ADR-0020) and, inside intake's own transaction,
the Invitee's assertion of the Company (`CompanyRegistry.assert_upload`).
Checking that assertion against the CIN the Report prints happens later, when
the issuer stage has run (`CompanyRegistry.resolve_report`).

Erasing a Report fans out to every store it can leave data in; the legacy
`DELETE /documents/{id}` and the Company-scoped delete share it. The stores
other modules own are reached through erase hooks they register at boot
(R3.4: `register_erase_hook`, called from `fdi.workers.composition`), so this
module names neither retrieval nor facts.
"""

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass

import structlog
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from fdi.infrastructure.storage.artifact_store import ArtifactStore
from fdi.modules.companies.erase import EraseContext, ReportEraseHook, ReportEraseHooks
from fdi.modules.companies.services.registry import CompanyRegistry, UnknownCompany
from fdi.modules.documents import (
    DocumentRepository,
    artifact_prefix,
    delete_source,
    intake_document,
)
from fdi.modules.documents.models import Document
from fdi.shared.hashing import sha256_hex

log = structlog.get_logger(__name__)


class FiledElsewhere(Exception):
    """These exact bytes are already a Report not filed under this Company."""

    def __init__(self, doc: Document) -> None:
        self.doc = doc
        where = (f"under another Company ({doc.company_id})" if doc.company_id
                 else "under no Company yet")
        super().__init__(
            f"this file is already Report {doc.id} ({doc.filename}), filed {where}; "
            "confirm or correct that Report's Company instead"
        )


@dataclass(frozen=True)
class Upload:
    """What an upload into a Company did. `created` is False when the same
    bytes were already this Company's Report: nothing changed, nothing to
    ingest."""

    doc: Document
    created: bool


async def upload_into_company(
    *,
    pdf: bytes,
    filename: str,
    company_id: str,
    invitee_id: str,
    fiscal_year: str | None,
    report_type: str,
    replaces: str | None,
    session_factory: async_sessionmaker[AsyncSession],
    store: ArtifactStore,
    on_created: Callable[[AsyncSession, Document], Awaitable[None]] | None = None,
) -> Upload:
    """Upload `pdf` into a Company as the Invitee's assertion.

    Raises `UnknownCompany` (no such Company), `InvalidCompanyInput` (a
    malformed Fiscal year or report type, or `replaces` not one of this
    Company's Reports) or `ReportExists` (the Company has another Report for
    that Fiscal year and type, and `replaces` does not name it) before
    anything is stored, and `FiledElsewhere` when
    the bytes are already a Report outside this Company. `on_created(session,
    doc)` runs only for a new row, inside the transaction that creates it and
    after the assertion is written -- where the Audit event and the request to read the
    Report go, so neither can be missing for a stored Report."""
    async with session_factory() as s:
        registry = CompanyRegistry(s, store)
        if await registry.get_company(company_id) is None:
            raise UnknownCompany(f"no Company {company_id}")
        doc_key = await registry.version_key(
            company_id, filename=filename, fiscal_year=fiscal_year,
            report_type=report_type, replaces=replaces,
        )
        # Validated here too, so a bad type is refused before the bytes are
        # stored, not inside intake's transaction.
        registry.check_report_type(report_type)
        # The same bytes again are the same Report, not a second one.
        if await DocumentRepository(s).get_by_checksum(sha256_hex(pdf)) is None:
            await registry.check_place(company_id, doc_key=doc_key, fiscal_year=fiscal_year,
                                       report_type=report_type)

    created: list[str] = []

    async def assert_then_record(session: AsyncSession, doc: Document) -> None:
        await CompanyRegistry(session, store).assert_upload(
            doc.id, company_id=company_id, invitee_id=invitee_id,
            fiscal_year=fiscal_year, report_type=report_type,
        )
        if on_created is not None:
            await on_created(session, doc)
        created.append(doc.id)

    doc = await intake_document(
        pdf=pdf, filename=filename, doc_key=doc_key, content_type="application/pdf",
        session_factory=session_factory, store=store, on_created=assert_then_record,
    )
    if doc.id in created:
        return Upload(doc=doc, created=True)
    if doc.company_id != company_id:
        raise FiledElsewhere(doc)
    return Upload(doc=doc, created=False)


# The process's hooks: registered at boot by `fdi.workers.composition`, in
# today's order -- the vector delete (retrieval), then the facts rebuild.
ERASE_HOOKS = ReportEraseHooks()


def register_erase_hook(hook: ReportEraseHook) -> None:
    ERASE_HOOKS.register(hook)


def _registered(hooks: ReportEraseHooks) -> tuple[ReportEraseHook, ...]:
    """Every erase used to delete the vectors and rebuild the facts; a
    process that never imported the composition root would silently skip
    both, so it refuses instead, before any effect."""
    registered = hooks.hooks()
    if not registered:
        raise RuntimeError(
            "no report erase hooks are registered: import fdi.workers.composition "
            "(the boot wiring) before erasing a Report"
        )
    return registered


async def erase_report(
    session: AsyncSession,
    *,
    doc: Document,
    store: ArtifactStore,
    services: Mapping[str, object],
    hooks: ReportEraseHooks = ERASE_HOOKS,
) -> None:
    """Erase a Report from each erase hook's store (Milvus) and, inside the caller's
    transaction, its Postgres row with its stage history and structure graph (ON DELETE
    CASCADE, ADR-0026). The caller records the Audit event, commits and then calls
    `after_erase`, which deletes its files.

    The files wait for the commit: if this fails, the Report stays, and to make its stored
    results again would pay for OCR again. Its search entries may then be gone; `index`
    writes them again for free. MinIO is asked first whether it answers, so that a
    deletion is refused while the files could not be deleted after it.

    The Report's lock is taken after MinIO and Milvus have answered: they can be slow, and
    no step could record its end meanwhile. Then the hooks' locks: the Financial facts of a
    Company go with the Report's Observations, and whoever derives them locks the Company
    first."""
    registered = _registered(hooks)
    await store.has_any(artifact_prefix(doc.id))
    ctx = EraseContext(session=session, store=store, doc_id=doc.id,
                       company_id=doc.company_id, services=services)
    for hook in registered:
        if hook.purge is not None:
            await hook.purge(ctx)
    documents = DocumentRepository(session)
    await documents.lock_for_deletion(doc.id)
    for hook in registered:
        if hook.lock is not None:
            await hook.lock(ctx)
    await documents.delete(doc.id)


async def after_erase(
    session: AsyncSession,
    *,
    doc_id: str,
    store: ArtifactStore,
    company_id: str | None,
    checksum: str | None,
    services: Mapping[str, object],
    hooks: ReportEraseHooks = ERASE_HOOKS,
) -> None:
    """After an erased Report's deletion committed: delete its stored results, extraction
    records and PDF, with what its steps stored until then, then run each erase hook's
    after-commit step, in registration order (retrieval removes late search entries; facts
    re-derives the Company's Financial facts from what remains)."""
    registered = _registered(hooks)
    await _delete_files(session, store, doc_id=doc_id, checksum=checksum)
    ctx = EraseContext(session=session, store=store, doc_id=doc_id,
                       company_id=company_id, services=services)
    for hook in registered:
        if hook.after_commit is not None:
            await hook.after_commit(ctx)


async def _delete_files(
    session: AsyncSession, store: ArtifactStore, *, doc_id: str, checksum: str | None
) -> None:
    """The Report is deleted by now, so a failure is only logged: with what to delete by
    hand, as nothing else refers to these files any more. If the process ends before this,
    only the Audit event `report.deleted` says what they were."""
    try:
        await store.delete_prefix(artifact_prefix(doc_id))
        await store.delete_prefix(f"extractions/{doc_id}/")
        if checksum is not None:
            await delete_source(session, store, checksum)
            await session.commit()
    except Exception as exc:  # noqa: BLE001
        log.warning("report.files_may_be_left", doc_id=doc_id, checksum=checksum,
                    error=repr(exc))
        await session.rollback()
