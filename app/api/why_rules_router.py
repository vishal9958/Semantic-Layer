from fastapi import APIRouter, Depends, HTTPException, status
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
from app.domain.why_rules import crud
from app.domain.why_rules.schemas import WhyRuleCreate, WhyRuleRead, WhyRuleUpdate

router = APIRouter(
    prefix="/api/workspaces/{workspace_id}/why-rules",
    tags=["why-rules"],
)


@router.post("", response_model=WhyRuleRead, status_code=status.HTTP_201_CREATED)
def create_why_rule(
    workspace_id: str,
    data: WhyRuleCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    return crud.create_why_rule(db, workspace_id, data, added_by=current_user.email)


@router.get("", response_model=list[WhyRuleRead])
def list_why_rules(
    workspace_id: str,
    db: Session = Depends(get_db),
    user_id: str = Depends(require_user_or_mcp_token),
    _role: str = Depends(require_workspace_viewer_flex),
):
    """Auth: Bearer token (frontend) or mcp_token query param (service-to-service)."""
    return crud.list_why_rules(db, workspace_id)


@router.put("/{rule_id}", response_model=WhyRuleRead)
def update_why_rule(
    workspace_id: str,
    rule_id: str,
    data: WhyRuleUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    item = crud.update_why_rule(db, workspace_id, rule_id, data)
    if not item:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Rule not found")
    return item


@router.delete("/{rule_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_why_rule(
    workspace_id: str,
    rule_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    if not crud.delete_why_rule(db, workspace_id, rule_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Rule not found")
