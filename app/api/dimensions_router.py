from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.api.deps import (
    get_current_user,
    get_db,
    require_user_or_mcp_token,
    require_workspace_editor,
    require_workspace_unlocked,
    require_workspace_viewer,
    require_workspace_viewer_flex,
)
from app.db.models.user import User
from app.domain.dimensions import crud
from app.domain.dimensions.schemas import (
    DimensionCandidatesResponse,
    SearchableDimensionCreate,
    SearchableDimensionRead,
    SearchableDimensionsResponse,
    SearchableDimensionUpdate,
)

router = APIRouter(
    prefix="/api/workspaces/{workspace_id}/dimensions",
    tags=["dimensions"],
)


@router.get("/searchable", response_model=SearchableDimensionsResponse)
def get_searchable_dimensions(
    workspace_id: str,
    db: Session = Depends(get_db),
    user_id: str = Depends(require_user_or_mcp_token),
    _role: str = Depends(require_workspace_viewer_flex),
):
    """
    Public contract: which (table, column) pairs are configured as searchable
    dimensions for this workspace. This backend does not execute the search
    itself — the consuming application uses table_name/column_name to search
    the actual warehouse.
    Auth: Bearer token, mcp_token, or email+password query params.
    """
    rows = crud.list_active_dimensions(db, workspace_id)
    return SearchableDimensionsResponse(dimensions=rows)


@router.get("", response_model=list[SearchableDimensionRead])
def list_dimensions(
    workspace_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _role: str = Depends(require_workspace_viewer),
):
    """Admin/management list — all entries (active + inactive) for the config UI."""
    return crud.list_dimensions(db, workspace_id)


@router.get("/candidates", response_model=DimensionCandidatesResponse)
def get_dimension_candidates(
    workspace_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _role: str = Depends(require_workspace_viewer),
):
    """
    Available (table, column) pairs to pick from, pulled from already-extracted
    schema — so the admin doesn't have to hand-type table/column names.
    """
    from app.domain.connection.crud import deserialize_db_table, list_db_tables_by_workspace

    rows = list_db_tables_by_workspace(db, workspace_id)
    candidates = []
    for row in rows:
        try:
            table = deserialize_db_table(row)
        except Exception:
            continue
        for col in table.columns or []:
            candidates.append({
                "table_name": table.full_name,
                "column_name": col.name,
                "data_type": col.data_type,
            })
    return DimensionCandidatesResponse(candidates=candidates)


@router.post("", response_model=SearchableDimensionRead, status_code=status.HTTP_201_CREATED)
def create_dimension(
    workspace_id: str,
    body: SearchableDimensionCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    key = body.key.strip() if body.key else None
    if key and crud.get_by_key(db, workspace_id, key):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"Dimension key '{key}' already exists in this workspace.")
    if not key:
        candidate_key = crud.slugify(body.label)
        if crud.get_by_key(db, workspace_id, candidate_key):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Auto-generated key '{candidate_key}' already exists in this workspace — provide an explicit key.",
            )
    return crud.create_dimension(db, workspace_id, body)


@router.patch("/{dimension_id}", response_model=SearchableDimensionRead)
def update_dimension(
    workspace_id: str,
    dimension_id: str,
    body: SearchableDimensionUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    if body.key is not None:
        existing = crud.get_by_key(db, workspace_id, body.key)
        if existing and existing.id != dimension_id:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"Dimension key '{body.key}' already exists in this workspace.")
    row = crud.update_dimension(db, workspace_id, dimension_id, body)
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Dimension not found")
    return row


@router.delete("/{dimension_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_dimension(
    workspace_id: str,
    dimension_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    if not crud.delete_dimension(db, workspace_id, dimension_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Dimension not found")
