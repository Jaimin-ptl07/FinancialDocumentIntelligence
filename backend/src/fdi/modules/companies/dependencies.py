"""Companies' request-scoped dependencies (ruling R3.7): what a Report's
erase hooks read, and the entity-resolution threshold. Moved out of
`fdi.api.deps`. Also the HTTP glue companies' and research's routers share
(R11.3): how a refused registry change becomes an HTTP error (`refused`), and
the mappers from the registry's values to the response bodies in
`fdi.modules.companies.schemas` (`change_out`, `report_out`)."""

from collections.abc import Mapping
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status

from fdi.modules.companies.schemas import (
    CandidatesOut,
    ChangeOut,
    CinCandidateOut,
    CompanyOut,
    ReportOut,
)
from fdi.modules.companies.services.registry import CompanyConflict, CompanyCurationError
from fdi.modules.companies.services.reports import ChangeView, CompanyView, ReportView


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


EraseServicesDep = Annotated[Mapping[str, object], Depends(get_erase_services)]
EntityThresholdDep = Annotated[float, Depends(get_entity_threshold)]


def refused(exc: CompanyCurationError) -> HTTPException:
    if isinstance(exc, CompanyConflict):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc))


def _company_out(c: CompanyView) -> CompanyOut:
    return CompanyOut(id=c.id, cin=c.cin, name=c.name, sector=c.sector)



def change_out(c: ChangeView) -> ChangeOut:
    return ChangeOut(
        action=c.action, invitee_id=c.invitee_id, invitee_email=c.invitee_email,
        at=c.at, detail=c.detail,
    )



def report_out(r: ReportView) -> ReportOut:
    candidates = r.candidates
    return ReportOut(
        doc_id=r.doc_id, doc_key=r.doc_key, version=r.version, filename=r.filename,
        fiscal_year=r.fiscal_year, fiscal_year_confidence=r.fiscal_year_confidence,
        fiscal_year_reason=r.fiscal_year_reason, fiscal_year_method=r.fiscal_year_method,
        period_start=r.period_start, period_end=r.period_end,
        report_type=r.report_type, company_id=r.company_id,
        link_status=r.link_status, link_method=r.link_method, link_reason=r.link_reason,
        candidates=(
            CandidatesOut(
                cins=[
                    CinCandidateOut(cin=c.cin, name=c.name, page=c.page)
                    for c in candidates.cins
                ],
                names=list(candidates.names),
                companies=[_company_out(c) for c in candidates.companies],
            )
            if candidates is not None else None
        ),
        last_change=change_out(r.last_change) if r.last_change is not None else None,
        bases_present=list(r.bases_present), processing_status=r.processing_status,
        page_count=r.page_count, uploaded_at=r.uploaded_at, stages_done=r.stages_done,
        stages_total=r.stages_total, failed_stage=r.failed_stage,
    )
