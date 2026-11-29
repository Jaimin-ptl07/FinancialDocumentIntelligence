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
`DELETE /documents/{id}` and the Company-scoped delete share it.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from fdi.pipeline.companies import CompanyRegistry, UnknownCompany
from fdi.pipeline.financial_facts import FinancialFactService
from fdi.pipeline.graphstore import GraphStore
from fdi.pipeline.intake import intake_document
from fdi.pipeline.vectorstore import VectorStore
from fdi.platform.db.models import Document
from fdi.platform.db.repository import DocumentRepository
from fdi.platform.storage.artifact_store import ArtifactStore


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


async def erase_report(
    session: AsyncSession,
    *,
    doc: Document,
    store: ArtifactStore,
    graph_store: GraphStore | None,
    vector_store: VectorStore | None,
) -> None:
    """Erase a Report from every store it can leave data in: the artifact
    store (its stage artifacts and extraction records), Neo4j, Milvus, and
    its Postgres row with its stage history. The caller records the Audit
    event and commits. The two MinIO prefixes go before the row, so a crash
    mid-way leaves an orphaned prefix (harmless, re-deletable) rather than a
    row with no artifacts behind it."""
    await store.delete_prefix(f"artifacts/{doc.id}/")
    await store.delete_prefix(f"extractions/{doc.id}/")
    if graph_store is not None:
        graph_store.delete_document(doc.id)
    if vector_store is not None:
        vector_store.delete_document(doc.id)
    await DocumentRepository(session).delete(doc.id)


async def rebuild_after_erase(
    session: AsyncSession, *, store: ArtifactStore, company_id: str | None
) -> None:
    """After an erased Report's deletion committed: its Observations went
    with it (ON DELETE CASCADE), so its Company's Financial facts are
    re-derived from what remains (S5) -- a fact it had won falls back to the
    next Report's figure."""
    if company_id is not None:
        await FinancialFactService(session=session, store=store).rebuild_company(company_id)
