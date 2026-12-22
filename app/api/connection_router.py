from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.api.deps import (
    get_current_user,
    get_db,
    require_workspace_editor,
    require_workspace_unlocked,
    require_workspace_viewer,
)
from app.db.models.user import User
from app.domain.connection import crud, service
from app.domain.connection.schemas import (
    ConnectionCreate,
    ConnectionRead,
    ConnectionTestRequest,
    ConnectionTestResponse,
    ConnectionUpdate,
)
from app.domain.workspace import crud as workspace_crud

router = APIRouter(
    prefix="/api/workspaces/{workspace_id}/connections",
    tags=["connections"],
    dependencies=[Depends(require_workspace_viewer)],
)


def _get_connection_or_404(db: Session, connection_id: str):
    conn = crud.get_connection(db, connection_id)
    if conn is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Connection not found")
    return conn


@router.post("/", response_model=ConnectionRead, status_code=status.HTTP_201_CREATED)
def create_connection(
    workspace_id: str,
    body: ConnectionCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    connection = crud.create_connection(db, body)

    # Mark the parent WorkspaceSource as active
    if body.workspace_source_id:
        source = workspace_crud.get_source(db, body.workspace_source_id)
        if source:
            from app.domain.workspace.schemas import WorkspaceSourceUpdate
            workspace_crud.update_source(db, body.workspace_source_id, WorkspaceSourceUpdate(status="active"))

    return connection


@router.get("/", response_model=list[ConnectionRead])
def list_connections(
    workspace_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return crud.list_connections(db, workspace_id)


@router.get("/{connection_id}", response_model=ConnectionRead)
def get_connection(
    workspace_id: str,
    connection_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return _get_connection_or_404(db, connection_id)


@router.patch("/{connection_id}", response_model=ConnectionRead)
def update_connection(
    workspace_id: str,
    connection_id: str,
    body: ConnectionUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    _get_connection_or_404(db, connection_id)
    return crud.update_connection(db, connection_id, body)


@router.delete("/{connection_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_connection(
    workspace_id: str,
    connection_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    _get_connection_or_404(db, connection_id)
    crud.delete_connection(db, connection_id)


@router.post("/test", response_model=ConnectionTestResponse)
def test_connection(
    workspace_id: str,
    body: ConnectionTestRequest,
    current_user: User = Depends(get_current_user),
    _role: str = Depends(require_workspace_editor),
):
    return service.test_connection(body)
