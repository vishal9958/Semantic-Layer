from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel

from app.domain.workspace.calendar import CalendarSettings


class WorkspaceCreate(BaseModel):
    name: str
    description: Optional[str] = None
    deterministic_intent_extraction: Optional[bool] = None
    environment: Optional[Literal["development", "uat", "production"]] = None


class WorkspaceUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    deterministic_intent_extraction: Optional[bool] = None
    # The organisation's calendar; null clears it. (GET/PUT/DELETE /api/workspaces/{id}/calendar do the same.)
    calendar: Optional[CalendarSettings] = None


class WorkspaceRead(BaseModel):
    id: str
    name: str
    description: Optional[str]
    owner_id: Optional[str]
    status: str
    deterministic_intent_extraction: Optional[bool] = None
    # None = no calendar configured for this workspace.
    calendar: Optional[CalendarSettings] = None
    is_locked: bool = False
    locked_at: Optional[datetime] = None
    locked_by_user_id: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    # The calling user's own resolved role for this workspace ("owner" for a
    # global-admin bypass) — populated by the router, not a DB column, so the
    # frontend can drive its UI without a second call.
    my_role: Optional[str] = None
    # Promotion pipeline (see WorkspacePromoteRequest below) — environment is a
    # plain label, not itself an access-control boundary; promoted_from_id is
    # set only on a workspace created/adopted as another one's promotion target.
    environment: Optional[str] = None
    promoted_from_id: Optional[str] = None
    # Live state of the most recent promotion INTO this workspace, if any —
    # poll GET .../promote/status for progress while "running"; the full
    # result (counts/warnings) is only on that endpoint, not here.
    promotion_status: Optional[str] = None

    model_config = {"from_attributes": True}


class WorkspaceLockRequest(BaseModel):
    secret_key: str


class WorkspaceUnlockRequest(BaseModel):
    secret_key: str


class WorkspaceListItem(BaseModel):
    id: str
    name: str
    status: str
    is_locked: bool = False
    created_at: datetime
    my_role: Optional[str] = None
    environment: Optional[str] = None
    promoted_from_id: Optional[str] = None
    promotion_status: Optional[str] = None

    model_config = {"from_attributes": True}


class WorkspaceMemberCreate(BaseModel):
    email: str
    role: Literal["owner", "editor", "viewer"]


class WorkspaceMemberUpdate(BaseModel):
    role: Literal["owner", "editor", "viewer"]


class WorkspaceMemberRead(BaseModel):
    id: str
    workspace_id: str
    user_id: str
    email: str
    role: str
    created_at: datetime

    model_config = {"from_attributes": True}


class WorkspaceSourceCreate(BaseModel):
    source_type: str
    display_name: str
    description: Optional[str] = None


class WorkspaceSourceUpdate(BaseModel):
    display_name: Optional[str] = None
    description: Optional[str] = None
    status: Optional[str] = None


class WorkspaceSourceRead(BaseModel):
    id: str
    workspace_id: str
    source_type: str
    display_name: str
    description: Optional[str] = None
    status: str
    context_summary: Optional[str]
    context_built_at: Optional[datetime]
    created_at: datetime
    updated_at: datetime
    document_count: Optional[int] = None

    model_config = {"from_attributes": True}


# ── Promotion (dev/uat/production pipeline) ─────────────────────────────────
# See app/domain/workspace/promotion.py for the full orchestration this drives.

class WorkspacePromoteRequest(BaseModel):
    environment: Literal["development", "uat", "production"]
    # Omit both to auto-create-or-reuse the target by (source, environment).
    # Pass target_workspace_id to explicitly reuse/adopt a specific existing
    # workspace as the target instead. target_name/description are only used
    # when a brand-new target workspace gets created.
    target_workspace_id: Optional[str] = None
    target_name: Optional[str] = None
    target_description: Optional[str] = None


class PromotionWarning(BaseModel):
    stage: Literal[
        "ontology", "examples", "rules", "tribal", "why_rules",
        "anomaly_pipelines", "anomaly_schedules",
        "table_curation", "relationships", "dimensions",
    ]
    code: str
    message: str
    source_ref: Optional[str] = None
    target_ref: Optional[str] = None


class PromotionStageResult(BaseModel):
    attempted: bool
    created: int = 0
    skipped: int = 0
    errors: list[dict] = []


class WorkspacePromoteResponse(BaseModel):
    source_workspace_id: str
    target_workspace_id: str
    target_created: bool
    environment: str
    promoted_at: datetime
    ontology_terms: PromotionStageResult
    query_examples: PromotionStageResult
    business_rules: PromotionStageResult
    tribal_knowledge: PromotionStageResult
    why_rules: PromotionStageResult
    anomaly_pipelines: PromotionStageResult
    anomaly_schedules: PromotionStageResult
    table_curation: PromotionStageResult
    relationships: PromotionStageResult
    searchable_dimensions: PromotionStageResult
    warnings: list[PromotionWarning] = []


class WorkspacePromoteAck(BaseModel):
    """Immediate response from POST .../promote — the actual copy/re-index
    work runs in the background (it can take minutes) and is tracked on the
    target workspace; poll GET .../promote/status (workspace_id = the
    target) for progress and the final WorkspacePromoteResponse."""
    source_workspace_id: str
    target_workspace_id: str
    target_created: bool
    environment: str
    status: Literal["running"] = "running"


class WorkspacePromoteStatus(BaseModel):
    status: Optional[Literal["running", "succeeded", "failed"]] = None
    progress: Optional[int] = None
    total: Optional[int] = None
    current_stage: Optional[str] = None
    error: Optional[str] = None
    result: Optional[WorkspacePromoteResponse] = None
