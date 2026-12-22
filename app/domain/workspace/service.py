from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.db.models.workspace import Workspace
from app.domain.workspace import crud
from app.domain.workspace.schemas import WorkspaceSourceRead


def activate_workspace(db: Session, workspace_id: str) -> Workspace:
    sources = crud.list_sources(db, workspace_id)
    if not sources:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot activate workspace with no sources attached",
        )
    all_error = all(s.status == "error" for s in sources)
    if all_error:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot activate workspace: all sources are in error status",
        )
    return crud.update_workspace_status(db, workspace_id, "active")


def archive_workspace(db: Session, workspace_id: str) -> Workspace:
    return crud.update_workspace_status(db, workspace_id, "archived")


def get_workspace_context(db: Session, workspace_id: str) -> list[WorkspaceSourceRead]:
    sources = crud.list_sources(db, workspace_id)
    return [WorkspaceSourceRead.model_validate(s) for s in sources]
