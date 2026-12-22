from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.deps import (
    get_current_user,
    get_db,
    require_user_or_mcp_token,
    require_workspace_editor,
    require_workspace_unlocked,
    require_workspace_viewer_flex,
)
from app.db.models.user import User
from app.domain.workspace import crud
from app.domain.workspace.calendar import CalendarSettings, WorkspaceCalendarResponse, effective_calendar

router = APIRouter(
    prefix="/api/workspaces/{workspace_id}/calendar",
    tags=["calendar"],
)


@router.get("", response_model=WorkspaceCalendarResponse)
def get_calendar(
    workspace_id: str,
    db: Session = Depends(get_db),
    user_id: str = Depends(require_user_or_mcp_token),
    _role: str = Depends(require_workspace_viewer_flex),
):
    """
    Public contract: the organisation's calendar rules for this workspace (fiscal-year start, timezone, week start, ...),
    which an application needs to turn "this year to date" or "last 7 days" into dates. `configured: false` means nobody
    has set one yet; `calendar` then carries the defaults and the client should use its own fallback settings instead.
    Auth: Bearer token, mcp_token, or email+password query params (same as the other workspace-metadata endpoints).
    """
    return effective_calendar(crud.get_calendar(db, workspace_id))


@router.put("", response_model=WorkspaceCalendarResponse)
def set_calendar(
    workspace_id: str,
    body: CalendarSettings,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    """Set the workspace's calendar (the whole object: a field left out gets its default)."""
    return effective_calendar(crud.set_calendar(db, workspace_id, body.model_dump()))


@router.delete("", response_model=WorkspaceCalendarResponse)
def clear_calendar(
    workspace_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    """Remove the workspace's calendar: it is "not configured" again and clients use their own fallback."""
    return effective_calendar(crud.set_calendar(db, workspace_id, None))
