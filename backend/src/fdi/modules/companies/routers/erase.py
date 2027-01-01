"""`DELETE /documents/{doc_id}`: the legacy, unversioned Report erase. It fans out
through companies' erase (`erase_report`, then `after_erase` once committed) --
the same path as the Company-scoped `DELETE /api/v1/companies/{id}/reports/{doc_id}`.

The composition root (`fdi.api.router`) includes it at its original position,
between documents' `intake_router` and documents' `router`, behind the
access-token gate."""

from fastapi import APIRouter, HTTPException, status

from fdi.infrastructure.db.engine import SessionDep
from fdi.modules.audit import audited, record_audit
from fdi.modules.audit.domain.events import ActorKind, AuditPath
from fdi.modules.companies.dependencies import EraseServicesDep
from fdi.modules.companies.services.filings import after_erase, erase_report
from fdi.modules.documents import DocumentRepository, StoreDep
from fdi.modules.identity import CurrentUserDep

router = APIRouter()


@router.delete("/documents/{doc_id}", status_code=status.HTTP_204_NO_CONTENT)
@audited("report.deleted")
async def delete_document(
    doc_id: str,
    session: SessionDep,
    store: StoreDep,
    erase_services: EraseServicesDep,
    user_id: CurrentUserDep,
) -> None:
    """Erase a filing so the same file can be re-uploaded and re-run from
    scratch -- Document.checksum is unique, so without this a re-upload of
    the same PDF just 404s into the old row instead of starting fresh.

    Fans out to every store a document can leave data in: Postgres (this
    row + its stage_run history), the artifact store (both the DAG-stage
    artifacts and any persisted extraction records), and Milvus; the
    structure graph goes with the row (ON DELETE CASCADE, ADR-0026). The
    files are deleted once the row's deletion has committed, so a deletion
    that fails loses nothing that was paid for; a crash between the two
    leaves files that the Audit event names.
    """
    repo = DocumentRepository(session)
    doc = await repo.get(doc_id)
    if doc is None:
        raise HTTPException(status_code=404, detail=f"document {doc_id} not found")
    company_id = doc.company_id
    filename, doc_key, version, fiscal_year, checksum = (
        doc.filename, doc.doc_key, doc.version, doc.fiscal_year, doc.checksum)

    await erase_report(session, doc=doc, store=store, services=erase_services)
    record_audit(
        session, action="report.deleted", path=AuditPath.FILINGS, subject_type="report",
        subject_id=doc_id, company_id=company_id, user_id=user_id, actor_kind=ActorKind.USER,
        summary=f"deleted {filename or doc_id} (version {version} of {doc_key})",
        details={"filename": filename, "doc_key": doc_key, "version": version,
                 "fiscal_year": fiscal_year, "checksum": checksum},
    )
    await session.commit()
    await after_erase(session, doc_id=doc_id, store=store, company_id=company_id,
                      checksum=checksum, services=erase_services)
