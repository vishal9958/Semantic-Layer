"""
Schema Monitor Router
Routes under /api/workspaces/{workspace_id}/connections/{connection_id}/monitor
"""
import logging

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.deps import (
    get_db,
    get_current_user,
    require_workspace_editor,
    require_workspace_unlocked,
    require_workspace_viewer,
)
from app.domain.connection.schema_crud import (
    create_baseline_snapshot,
    get_snapshot,
    update_change_status,
    upsert_snapshot,
)
from app.domain.connection.schema_monitor_service import (
    approve_suggestion,
    detect_changes_background,
    generate_suggestions,
    list_checkable_tables,
    reject_suggestion,
)

router = APIRouter(
    prefix="/api/workspaces/{workspace_id}/connections/{connection_id}/monitor",
    tags=["Schema Monitor"],
    dependencies=[Depends(get_current_user), Depends(require_workspace_viewer)],
)

logger = logging.getLogger(__name__)


# ── GET /changes ───────────────────────────────────────────────────────────────

@router.get("/changes")
def get_changes(workspace_id: str, connection_id: str, db: Session = Depends(get_db)):
    """Return the current snapshot (pending changes + history)."""
    snapshot = get_snapshot(db, workspace_id)
    if not snapshot:
        snapshot = create_baseline_snapshot(db, workspace_id)
    return snapshot


# ── GET /checkable-tables ──────────────────────────────────────────────────────

@router.get("/checkable-tables")
async def get_checkable_tables(workspace_id: str, connection_id: str, db: Session = Depends(get_db)):
    """
    Picker source for 'select tables to check' — every already-cataloged
    table plus every live table/view the connection currently has, each
    tagged is_cataloged. Selecting a cataloged one checks it for drift;
    selecting a not-yet-cataloged one brings it in as new on check.
    """
    tables = await list_checkable_tables(db, workspace_id, connection_id)
    return {"tables": tables}


# ── POST /changes/check ────────────────────────────────────────────────────────

class CheckForChangesRequest(BaseModel):
    selected_tables: list[str]


@router.post("/changes/check")
async def check_for_changes(
    workspace_id: str,
    connection_id: str,
    body: CheckForChangesRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    _role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    """Trigger schema change detection in the background, scoped to
    body.selected_tables (see GET .../checkable-tables for the picker
    source) — not the whole connection."""
    if not body.selected_tables:
        raise HTTPException(status_code=400, detail="selected_tables cannot be empty")

    snapshot = get_snapshot(db, workspace_id)
    if not snapshot:
        snapshot = create_baseline_snapshot(db, workspace_id)
    if snapshot.check_in_progress:
        raise HTTPException(
            status_code=409,
            detail="A schema check is already in progress for this workspace",
        )
    snapshot.check_in_progress = True
    upsert_snapshot(db, workspace_id, snapshot)

    background_tasks.add_task(detect_changes_background, workspace_id, connection_id, body.selected_tables)
    return {"success": True, "message": "Schema check started", "selected_count": len(body.selected_tables)}


# ── GET /status ────────────────────────────────────────────────────────────────

@router.get("/status")
def get_monitor_status(workspace_id: str, connection_id: str, db: Session = Depends(get_db)):
    """Fast status poll — never blocks. Returns check_in_progress and counts."""
    snapshot = get_snapshot(db, workspace_id)
    if not snapshot:
        return {
            "check_in_progress": False,
            "refresh_step": None,
            "refresh_step_detail": "No snapshot — trigger a check first",
            "last_checked_at": None,
        }
    result = {
        "check_in_progress": snapshot.check_in_progress,
        "refresh_step": snapshot.refresh_step,
        "refresh_step_detail": snapshot.refresh_step_detail,
        "last_checked_at": snapshot.last_checked_at,
    }
    if not snapshot.check_in_progress:
        result["summary"] = {
            "pending_changes": len(snapshot.pending_changes),
            "pending_suggestions": len(snapshot.pending_suggestions),
            "suggestion_history": len(snapshot.suggestion_history),
        }
    return result


# ── GET / (monitor payload) ────────────────────────────────────────────────────

@router.get("")
def get_monitor(workspace_id: str, connection_id: str, db: Session = Depends(get_db)):
    """
    Monitor tab payload — pending changes + suggestions. No more blocked/
    unblocked flags: table-layer description updates now apply immediately as
    part of accepting a change (see PUT .../changes/{id}/accept), so a
    pending suggestion here is always ontology-layer and immediately
    actionable — there's nothing left for it to be blocked on.
    """
    snapshot = get_snapshot(db, workspace_id)
    if not snapshot:
        snapshot = create_baseline_snapshot(db, workspace_id)

    pending = snapshot.pending_suggestions
    table_layer = [s for s in pending if s.layer == "table"]
    ontology_layer = [s for s in pending if s.layer == "ontology"]

    return {
        "check_in_progress": snapshot.check_in_progress,
        "last_checked_at": snapshot.last_checked_at,
        "pending_changes": snapshot.pending_changes,
        "pending_suggestions": pending,
        "suggestion_history": snapshot.suggestion_history,
        "summary": {
            "total_pending": len(pending),
            "table_layer": len(table_layer),
            "ontology_layer": len(ontology_layer),
        },
    }


# ── PUT /changes/{change_id}/accept ───────────────────────────────────────────

@router.put("/changes/{change_id}/accept")
async def accept_change(
    workspace_id: str,
    connection_id: str,
    change_id: str,
    db: Session = Depends(get_db),
    _role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    """
    Accept a schema change — applies it to the stored table (all 11
    change_types now actually update something; see apply_change), moves it
    to history, then generates any ontology-layer review suggestions for it
    (business rules/tribal knowledge/terms/examples that may reference what
    changed) and returns them inline — those still need a separate approve/
    reject via PUT .../suggestions/{id}, since their content is a "please
    review this" flag, not a value safe to auto-apply.
    """
    from app.domain.connection.schema_monitor_service import apply_change

    snapshot = get_snapshot(db, workspace_id)
    if not snapshot:
        raise HTTPException(status_code=404, detail="Snapshot not found")
    change = next((c for c in snapshot.pending_changes if c.change_id == change_id), None)
    if change is None:
        raise HTTPException(status_code=404, detail="Change not found")

    await apply_change(workspace_id, connection_id, change_id, db)
    updated = update_change_status(db, workspace_id, change_id, "accepted")

    new_suggestions = generate_suggestions(workspace_id, [change], db)
    if new_suggestions:
        updated.pending_suggestions.extend(new_suggestions)
        upsert_snapshot(db, workspace_id, updated)

    return {"success": True, "snapshot": updated, "ontology_suggestions": new_suggestions}


# ── PUT /changes/{change_id}/dismiss ──────────────────────────────────────────

@router.put("/changes/{change_id}/dismiss")
def dismiss_change(
    workspace_id: str,
    connection_id: str,
    change_id: str,
    db: Session = Depends(get_db),
    _role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    """Dismiss a schema change without applying it."""
    updated = update_change_status(db, workspace_id, change_id, "dismissed")
    if not updated:
        raise HTTPException(status_code=404, detail="Change not found")
    return {"success": True, "snapshot": updated}


# ── PUT /suggestions/{suggestion_id}/approve ──────────────────────────────────

class ApproveSuggestionRequest(BaseModel):
    reviewed_value: str


@router.put("/suggestions/{suggestion_id}/approve")
async def approve_suggestion_route(
    workspace_id: str,
    connection_id: str,
    suggestion_id: str,
    req: ApproveSuggestionRequest,
    db: Session = Depends(get_db),
    _role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    """
    Approve a suggestion — writes reviewed_value into the referenced ontology
    content (rule/tribal entry/term/example). These are always immediately
    actionable now; table-layer description updates already applied at
    accept-time (see PUT .../changes/{id}/accept), so there's nothing left
    to gate this on.
    """
    sugg, result = await approve_suggestion(workspace_id, suggestion_id, req.reviewed_value, db)
    if sugg is None:
        status = 400 if "Must approve" in str(result) else 404
        raise HTTPException(status_code=status, detail=result)
    return {
        "success": True,
        "suggestion": sugg,
        "remaining_pending": len(get_snapshot(db, workspace_id).pending_suggestions),
        "remaining_blocked": result,
    }


# ── PUT /suggestions/{suggestion_id}/reject ───────────────────────────────────

@router.put("/suggestions/{suggestion_id}/reject")
def reject_suggestion_route(
    workspace_id: str,
    connection_id: str,
    suggestion_id: str,
    db: Session = Depends(get_db),
    _role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    """Reject a suggestion — no changes applied. Moves to history as rejected."""
    sugg, err = reject_suggestion(workspace_id, suggestion_id, db)
    if sugg is None:
        raise HTTPException(status_code=404, detail=err)
    return {"success": True, "suggestion": sugg}
