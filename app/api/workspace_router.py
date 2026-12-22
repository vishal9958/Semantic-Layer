import json

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.api.deps import (
    get_current_user,
    get_db,
    require_admin,
    require_can_create_workspace,
    require_workspace_editor,
    require_workspace_editor_flex_np,
    require_workspace_owner,
    require_workspace_unlocked,
    require_workspace_viewer,
    require_workspace_viewer_flex_np,
)
from app.db.models.user import User
from app.domain.workspace import crud, promotion, service
from app.domain.workspace.schemas import (
    WorkspaceCreate,
    WorkspaceListItem,
    WorkspaceLockRequest,
    WorkspaceMemberCreate,
    WorkspaceMemberRead,
    WorkspaceMemberUpdate,
    WorkspacePromoteAck,
    WorkspacePromoteRequest,
    WorkspacePromoteResponse,
    WorkspacePromoteStatus,
    WorkspaceRead,
    WorkspaceSourceCreate,
    WorkspaceSourceRead,
    WorkspaceSourceUpdate,
    WorkspaceUnlockRequest,
    WorkspaceUpdate,
)

router = APIRouter(prefix="/api/workspaces", tags=["workspaces"])


def _to_workspace_read(ws, my_role: str | None) -> WorkspaceRead:
    read = WorkspaceRead.model_validate(ws)
    read.my_role = my_role
    return read


def _get_workspace_or_404(db: Session, workspace_id: str):
    workspace = crud.get_workspace(db, workspace_id)
    if workspace is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workspace not found")
    return workspace


def _get_source_or_404(db: Session, source_id: str):
    source = crud.get_source(db, source_id)
    if source is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Source not found")
    return source


# ── Workspace CRUD ────────────────────────────────────────────────────────────

@router.post("/", response_model=WorkspaceRead, status_code=status.HTTP_201_CREATED)
def create_workspace(
    body: WorkspaceCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_can_create_workspace),
):
    ws = crud.create_workspace(db, current_user.id, body)
    return _to_workspace_read(ws, "owner")


@router.get("/", response_model=list[WorkspaceListItem])
def list_workspaces(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    workspaces = crud.list_workspaces_for_user(db, current_user)
    items = []
    for ws in workspaces:
        item = WorkspaceListItem.model_validate(ws)
        item.my_role = "owner" if current_user.role == "admin" else crud.get_member_role(db, ws.id, current_user.id)
        items.append(item)
    return items


@router.get("/{workspace_id}", response_model=WorkspaceRead)
def get_workspace(
    workspace_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    my_role: str = Depends(require_workspace_viewer),
):
    ws = _get_workspace_or_404(db, workspace_id)
    return _to_workspace_read(ws, my_role)


@router.patch("/{workspace_id}", response_model=WorkspaceRead)
def update_workspace(
    workspace_id: str,
    body: WorkspaceUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    my_role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    _get_workspace_or_404(db, workspace_id)
    ws = crud.update_workspace(db, workspace_id, body)
    return _to_workspace_read(ws, my_role)


@router.delete("/{workspace_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_workspace(
    workspace_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _role: str = Depends(require_workspace_owner),
    _locked: None = Depends(require_workspace_unlocked),
):
    _get_workspace_or_404(db, workspace_id)
    crud.delete_workspace(db, workspace_id)


# ── Status transitions ────────────────────────────────────────────────────────

@router.post("/{workspace_id}/activate", response_model=WorkspaceRead)
def activate_workspace(
    workspace_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    my_role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    _get_workspace_or_404(db, workspace_id)
    ws = service.activate_workspace(db, workspace_id)
    return _to_workspace_read(ws, my_role)


@router.post("/{workspace_id}/archive", response_model=WorkspaceRead)
def archive_workspace(
    workspace_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    my_role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    _get_workspace_or_404(db, workspace_id)
    ws = service.archive_workspace(db, workspace_id)
    return _to_workspace_read(ws, my_role)


# ── Lock / unlock (production freeze) ─────────────────────────────────────────

@router.post("/{workspace_id}/lock", response_model=WorkspaceRead)
def lock_workspace(
    workspace_id: str,
    body: WorkspaceLockRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    my_role: str = Depends(require_workspace_owner),
):
    """Engage the lock with a caller-chosen secret key. Owner-tier only — tightened
    from "any logged-in user" now that workspace roles exist. Fails with 409 if the
    workspace is already locked — unlock it first to rotate the key."""
    _get_workspace_or_404(db, workspace_id)
    try:
        ws = crud.lock_workspace(db, workspace_id, body.secret_key, current_user.id)
        return _to_workspace_read(ws, my_role)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Workspace is already locked — unlock it before setting a new key.",
        )


@router.post("/{workspace_id}/unlock", response_model=WorkspaceRead)
def unlock_workspace(
    workspace_id: str,
    body: WorkspaceUnlockRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    my_role: str = Depends(require_workspace_owner),
):
    """Unlock with the matching secret key. Owner-tier only. Not gated by
    require_workspace_unlocked — this endpoint must work precisely while the
    workspace is locked."""
    _get_workspace_or_404(db, workspace_id)
    try:
        ws = crud.unlock_workspace(db, workspace_id, body.secret_key)
        return _to_workspace_read(ws, my_role)
    except ValueError as e:
        if str(e) == "bad_secret":
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Incorrect secret key")
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Workspace is not locked")


@router.post("/{workspace_id}/promote", response_model=WorkspacePromoteAck)
def promote_workspace(
    workspace_id: str,
    body: WorkspacePromoteRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    my_role: str = Depends(require_workspace_owner),
):
    """
    Kicks off replacing the target workspace's promotable content (ontology/
    rules/examples/tribal knowledge/why-rules/anomaly config, plus table
    curation/relationships/dimensions once the target has its own schema)
    with this workspace's current state. Connections are never touched.
    Owner-tier is required on BOTH source (this Depends) and target (checked
    inside promotion.start_promotion, since target_workspace_id is
    body-sourced and can't be a path-param Depends).

    The actual copy/re-index work runs in the background — it can take
    minutes on a workspace with a lot of content — and this returns as soon
    as the target is resolved/validated. Poll GET
    /{target_workspace_id}/promote/status for progress and the final result;
    see app/domain/workspace/promotion.py.
    """
    _get_workspace_or_404(db, workspace_id)
    ack = promotion.start_promotion(db, workspace_id, body, current_user)
    background_tasks.add_task(
        promotion.run_promotion_background,
        source_workspace_id=workspace_id,
        target_workspace_id=ack.target_workspace_id,
        environment=body.environment,
        target_created=ack.target_created,
    )
    return ack


@router.get("/{workspace_id}/promote/status", response_model=WorkspacePromoteStatus)
def get_promotion_status(
    workspace_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _role: str = Depends(require_workspace_viewer),
):
    """Poll this on the TARGET workspace's id (the one passed as
    target_workspace_id in POST .../promote's response) to track an
    in-progress promotion and retrieve its final result once done."""
    workspace = _get_workspace_or_404(db, workspace_id)
    result = None
    if workspace.promotion_status == "succeeded" and workspace.promotion_result_json:
        result = WorkspacePromoteResponse.model_validate(json.loads(workspace.promotion_result_json))
    return WorkspacePromoteStatus(
        status=workspace.promotion_status,
        progress=workspace.promotion_progress,
        total=workspace.promotion_total,
        current_stage=workspace.promotion_current_stage,
        error=workspace.promotion_error,
        result=result,
    )


@router.post("/{workspace_id}/force-unlock", response_model=WorkspaceRead, dependencies=[Depends(require_admin)])
def force_unlock_workspace(
    workspace_id: str,
    db: Session = Depends(get_db),
):
    """Admin-only break-glass recovery for a lost/forgotten secret key — bypasses
    the secret entirely. Not gated by require_workspace_unlocked."""
    _get_workspace_or_404(db, workspace_id)
    return crud.force_unlock_workspace(db, workspace_id)


# ── Sources ───────────────────────────────────────────────────────────────────

@router.get("/{workspace_id}/sources", response_model=list[WorkspaceSourceRead])
def list_sources(
    workspace_id: str,
    db: Session = Depends(get_db),
    _role: str = Depends(require_workspace_viewer_flex_np),
):
    """
    Flex auth, password-free (Bearer or mcp_token/API key only) — an external
    integration (e.g. an MCP service account) needs to list sources to
    discover the source_id it uploads documents into; see document_router.py's
    /upload. No email+password fallback: this is a service-to-service surface.
    """
    _get_workspace_or_404(db, workspace_id)
    return crud.list_sources(db, workspace_id)


@router.post("/{workspace_id}/sources", response_model=WorkspaceSourceRead, status_code=status.HTTP_201_CREATED)
def add_source(
    workspace_id: str,
    body: WorkspaceSourceCreate,
    db: Session = Depends(get_db),
    _role: str = Depends(require_workspace_editor_flex_np),
    _locked: None = Depends(require_workspace_unlocked),
):
    """Password-free flex auth (Bearer or mcp_token/API key) — an editor-tier
    MCP service account can create its own source, not just list ones a human
    already made, for a fully self-serve integration."""
    workspace = _get_workspace_or_404(db, workspace_id)
    if body.source_type == "structured":
        existing = crud.list_sources(db, workspace_id)
        if any(s.source_type == "structured" for s in existing):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This workspace already has a structured source — only one is allowed. "
                       "Delete the existing structured source before adding a new one.",
            )
    source = crud.add_source(db, workspace_id, body)
    if workspace.status == "draft":
        # First source ever added — a workspace with no sources can't do anything
        # useful, so there's no reason to make the user separately hit /activate.
        crud.update_workspace_status(db, workspace_id, "active")
    return source


@router.patch("/{workspace_id}/sources/{source_id}", response_model=WorkspaceSourceRead)
def update_source(
    workspace_id: str,
    source_id: str,
    body: WorkspaceSourceUpdate,
    db: Session = Depends(get_db),
    _role: str = Depends(require_workspace_editor_flex_np),
    _locked: None = Depends(require_workspace_unlocked),
):
    _get_workspace_or_404(db, workspace_id)
    _get_source_or_404(db, source_id)
    return crud.update_source(db, source_id, body)


@router.get("/{workspace_id}/sources/{source_id}/documents")
def list_source_documents(
    workspace_id: str,
    source_id: str,
    db: Session = Depends(get_db),
    _role: str = Depends(require_workspace_viewer_flex_np),
):
    _get_workspace_or_404(db, workspace_id)
    source = _get_source_or_404(db, source_id)
    if source.source_type != "unstructured":
        raise HTTPException(status_code=400, detail="Only unstructured sources have documents")
    from app.domain.document import crud as doc_crud
    docs = doc_crud.list_documents_in_source(db, source_id)
    results = []
    for doc in docs:
        profile = doc_crud.get_profile(db, doc.id)
        results.append({
            "id": doc.id,
            "source_id": doc.source_id,
            "workspace_id": doc.workspace_id,
            "version": doc.version,
            "original_filename": doc.original_filename,
            "mime_type": doc.mime_type,
            "blob_path": doc.blob_path,
            "file_size": doc.file_size,
            "is_active": doc.is_active,
            "status": doc.status,
            "uploaded_by": doc.uploaded_by,
            "uploaded_at": doc.uploaded_at.isoformat(),
            "profile": None,
        })
    return results


@router.delete("/{workspace_id}/sources/{source_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_source(
    workspace_id: str,
    source_id: str,
    db: Session = Depends(get_db),
    _role: str = Depends(require_workspace_editor_flex_np),
    _locked: None = Depends(require_workspace_unlocked),
):
    _get_workspace_or_404(db, workspace_id)
    _get_source_or_404(db, source_id)
    crud.delete_source(db, source_id)


# ── Membership management ─────────────────────────────────────────────────────

@router.get("/{workspace_id}/members", response_model=list[WorkspaceMemberRead])
def list_members(
    workspace_id: str,
    db: Session = Depends(get_db),
    _role: str = Depends(require_workspace_viewer),
):
    _get_workspace_or_404(db, workspace_id)
    return crud.list_members(db, workspace_id)


@router.post("/{workspace_id}/members", response_model=WorkspaceMemberRead, status_code=status.HTTP_201_CREATED)
def add_member(
    workspace_id: str,
    body: WorkspaceMemberCreate,
    db: Session = Depends(get_db),
    _role: str = Depends(require_workspace_owner),
):
    _get_workspace_or_404(db, workspace_id)
    try:
        return crud.add_member(db, workspace_id, body.email, body.role)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No account exists for that email — ask them to sign up first (or an admin to create one), then add them.",
        )


@router.patch("/{workspace_id}/members/{member_id}", response_model=WorkspaceMemberRead)
def update_member(
    workspace_id: str,
    member_id: str,
    body: WorkspaceMemberUpdate,
    db: Session = Depends(get_db),
    _role: str = Depends(require_workspace_owner),
):
    _get_workspace_or_404(db, workspace_id)
    try:
        return crud.update_member_role(db, workspace_id, member_id, body.role)
    except LookupError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Member not found")
    except ValueError:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Workspace must always have at least one owner.")


@router.delete("/{workspace_id}/members/{member_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_member(
    workspace_id: str,
    member_id: str,
    db: Session = Depends(get_db),
    _role: str = Depends(require_workspace_owner),
):
    _get_workspace_or_404(db, workspace_id)
    try:
        crud.remove_member(db, workspace_id, member_id)
    except LookupError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Member not found")
    except ValueError:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Workspace must always have at least one owner.")
