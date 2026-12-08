"""`/api/v1/workspaces`: an Invitee's personal working sets of Companies.

A Workspace is a focus list, never an access boundary (#16). Each one is
visible only to the Invitee who owns it, and someone else's Workspace is the
same 404 as a missing one -- never 403, which would confirm it exists. All
of it goes through `fdi.pipeline.workspaces.WorkspaceService`, never the
tables; the Company routes never consult Workspaces."""


from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field

from fdi.infrastructure.db.engine import SessionDep
from fdi.modules.audit.dependencies import audited
from fdi.modules.audit.domain.events import ActorKind, AuditPath
from fdi.modules.audit.repositories.events import record_audit
from fdi.modules.identity import CurrentUserDep
from fdi.pipeline.workspaces import (
    UnknownCompany,
    WorkspaceService,
    WorkspaceSummary,
    WorkspaceView,
)

router = APIRouter(prefix="/workspaces", tags=["workspaces"])


class WorkspaceIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)


class WorkspaceCompanyOut(BaseModel):
    id: str
    cin: str
    name: str


class WorkspaceOut(BaseModel):
    id: str
    name: str
    companies: list[WorkspaceCompanyOut]


class WorkspaceSummaryOut(BaseModel):
    id: str
    name: str


class WorkspaceListOut(BaseModel):
    workspaces: list[WorkspaceSummaryOut]


def _out(w: WorkspaceView) -> WorkspaceOut:
    return WorkspaceOut(
        id=w.id,
        name=w.name,
        companies=[WorkspaceCompanyOut(id=c.id, cin=c.cin, name=c.name) for c in w.companies],
    )


def _summary_out(w: WorkspaceSummary) -> WorkspaceSummaryOut:
    return WorkspaceSummaryOut(id=w.id, name=w.name)


def _audit(
    session: SessionDep, user_id: str, action: str, workspace_id: str, summary: str,
    *, company_id: str | None = None, details: dict[str, object] | None = None,
) -> None:
    record_audit(
        session, action=action, path=AuditPath.RESEARCH, subject_type="workspace",
        subject_id=workspace_id, workspace_id=workspace_id, company_id=company_id,
        user_id=user_id, actor_kind=ActorKind.USER, summary=summary, details=details,
    )


def _not_found(workspace_id: str) -> HTTPException:
    return HTTPException(status_code=404, detail=f"workspace {workspace_id} not found")


@router.post("", response_model=WorkspaceOut, status_code=status.HTTP_201_CREATED)
@audited("workspace.created")
async def create_workspace(
    payload: WorkspaceIn, session: SessionDep, user_id: CurrentUserDep
) -> WorkspaceOut:
    workspace = await WorkspaceService(session, user_id).create(payload.name)
    _audit(session, user_id, "workspace.created", workspace.id,
           f"created the Workspace {workspace.name}", details={"name": workspace.name})
    await session.commit()
    return _out(workspace)


@router.get("", response_model=WorkspaceListOut)
async def list_workspaces(session: SessionDep, user_id: CurrentUserDep) -> WorkspaceListOut:
    workspaces = await WorkspaceService(session, user_id).list_mine()
    return WorkspaceListOut(workspaces=[_summary_out(w) for w in workspaces])


@router.get("/{workspace_id}", response_model=WorkspaceOut)
async def get_workspace(
    workspace_id: str, session: SessionDep, user_id: CurrentUserDep
) -> WorkspaceOut:
    workspace = await WorkspaceService(session, user_id).get(workspace_id)
    if workspace is None:
        raise _not_found(workspace_id)
    return _out(workspace)


@router.patch("/{workspace_id}", response_model=WorkspaceOut)
@audited("workspace.renamed")
async def rename_workspace(
    workspace_id: str, payload: WorkspaceIn, session: SessionDep, user_id: CurrentUserDep
) -> WorkspaceOut:
    service = WorkspaceService(session, user_id)
    before = await service.get(workspace_id)
    workspace = await service.rename(workspace_id, payload.name)
    if workspace is None or before is None:
        raise _not_found(workspace_id)
    _audit(session, user_id, "workspace.renamed", workspace_id,
           f"renamed the Workspace {before.name} to {workspace.name}",
           details={"name": [before.name, workspace.name]})
    await session.commit()
    return _out(workspace)


@router.delete("/{workspace_id}", status_code=status.HTTP_204_NO_CONTENT)
@audited("workspace.deleted")
async def delete_workspace(
    workspace_id: str, session: SessionDep, user_id: CurrentUserDep
) -> None:
    service = WorkspaceService(session, user_id)
    before = await service.get(workspace_id)
    if before is None or not await service.delete(workspace_id):
        raise _not_found(workspace_id)
    _audit(session, user_id, "workspace.deleted", workspace_id,
           f"deleted the Workspace {before.name}",
           details={"name": before.name, "company_ids": [c.id for c in before.companies]})
    await session.commit()


@router.put("/{workspace_id}/companies/{company_id}", response_model=WorkspaceOut)
@audited("workspace.company_added")
async def add_company(
    workspace_id: str, company_id: str, session: SessionDep, user_id: CurrentUserDep
) -> WorkspaceOut:
    """Idempotent: putting a Company that is already there changes nothing."""
    try:
        workspace = await WorkspaceService(session, user_id).add_company(
            workspace_id, company_id
        )
    except UnknownCompany:
        raise HTTPException(
            status_code=404, detail=f"company {company_id} not found"
        ) from None
    if workspace is None:
        raise _not_found(workspace_id)
    name = next((c.name for c in workspace.companies if c.id == company_id), company_id)
    _audit(session, user_id, "workspace.company_added", workspace_id,
           f"added {name} to the Workspace {workspace.name}", company_id=company_id)
    await session.commit()
    return _out(workspace)


@router.delete("/{workspace_id}/companies/{company_id}", response_model=WorkspaceOut)
@audited("workspace.company_removed")
async def remove_company(
    workspace_id: str, company_id: str, session: SessionDep, user_id: CurrentUserDep
) -> WorkspaceOut:
    """Idempotent: removing a Company that isn't there changes nothing."""
    workspace = await WorkspaceService(session, user_id).remove_company(
        workspace_id, company_id
    )
    if workspace is None:
        raise _not_found(workspace_id)
    _audit(session, user_id, "workspace.company_removed", workspace_id,
           f"removed a Company from the Workspace {workspace.name}", company_id=company_id)
    await session.commit()
    return _out(workspace)
