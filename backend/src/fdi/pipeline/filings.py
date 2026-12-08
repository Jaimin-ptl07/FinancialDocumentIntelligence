"""A Company's filings: uploading a Report into it, and erasing one (UX2, #83).

Uploading INTO a Company wraps the one intake path (`intake_document`, the
same as the legacy `POST /documents`) rather than repeating it: checksum,
dedup, content-addressed store, next version of a `doc_key`. What it adds is
which `doc_key` (so a re-upload for the same Company, Fiscal year and type is
the next version of that Report, S2.6) and, inside intake's own transaction,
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

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from fdi.infrastructure.storage.artifact_store import ArtifactStore
from fdi.modules.documents.services.intake import intake_document
from fdi.pipeline.companies import CompanyRegistry, UnknownCompany
from fdi.platform.db.models import Document
from fdi.platform.db.repository import DocumentRepository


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
    Company's Reports) before anything is stored, and `FiledElsewhere` when
    the bytes are already a Report outside this Company. `on_created(session,
    doc)` runs only for a new row, inside the transaction that creates it and
    after the assertion is written -- where the Audit event goes."""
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


@dataclass(frozen=True)
class EraseContext:
    """What an erase hook is given: the caller's session and artifact store,
    the erased Report and its Company (None when it had none), and the
    request's clients keyed by name (`"vector_store"`; a value may be None
    when that backend is unconfigured)."""

    session: AsyncSession
    store: ArtifactStore
    doc_id: str
    company_id: str | None
    services: Mapping[str, object]


@dataclass(frozen=True)
class ReportEraseHook:
    """Another module's part of erasing a Report. `purge` runs inside the
    caller's transaction, after the artifact prefixes and before the
    Postgres row is deleted; `after_commit` runs once the caller has
    committed the deletion."""

    name: str
    purge: Callable[[EraseContext], Awaitable[None]] | None = None
    after_commit: Callable[[EraseContext], Awaitable[None]] | None = None


class ReportEraseHooks:
    """The erase hooks, run in registration order."""

    def __init__(self) -> None:
        self._hooks: dict[str, ReportEraseHook] = {}

    def register(self, hook: ReportEraseHook) -> None:
        if hook.name in self._hooks:
            raise ValueError(f"erase hook {hook.name!r} is already registered")
        self._hooks[hook.name] = hook

    def hooks(self) -> tuple[ReportEraseHook, ...]:
        return tuple(self._hooks.values())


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
    """Erase a Report from every store it can leave data in: the artifact
    store (its stage artifacts and extraction records), each erase hook's
    store (Milvus), and its Postgres row with its stage history -- its
    structure graph goes with the row (graph_node/graph_edge ON DELETE
    CASCADE, ADR-0026), inside the caller's transaction. The caller records
    the Audit event, commits and then calls `after_erase`. The two MinIO
    prefixes go before the row, so a crash mid-way leaves an orphaned prefix
    (harmless, re-deletable) rather than a row with no artifacts behind it."""
    registered = _registered(hooks)
    await store.delete_prefix(f"artifacts/{doc.id}/")
    await store.delete_prefix(f"extractions/{doc.id}/")
    ctx = EraseContext(session=session, store=store, doc_id=doc.id,
                       company_id=doc.company_id, services=services)
    for hook in registered:
        if hook.purge is not None:
            await hook.purge(ctx)
    await DocumentRepository(session).delete(doc.id)


async def after_erase(
    session: AsyncSession,
    *,
    doc_id: str,
    store: ArtifactStore,
    company_id: str | None,
    services: Mapping[str, object],
    hooks: ReportEraseHooks = ERASE_HOOKS,
) -> None:
    """After an erased Report's deletion committed: each erase hook's
    after-commit step, in registration order (facts re-derives its
    Company's Financial facts from what remains)."""
    ctx = EraseContext(session=session, store=store, doc_id=doc_id,
                       company_id=company_id, services=services)
    for hook in _registered(hooks):
        if hook.after_commit is not None:
            await hook.after_commit(ctx)
