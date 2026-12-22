from typing import Optional

from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.orm import Session

from app.core.security import decode_token
from app.db.models.user import User
from app.db.session import get_db

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/auth/login/form")
oauth2_scheme_optional = OAuth2PasswordBearer(tokenUrl="/api/auth/login/form", auto_error=False)

# Re-export so routers only need to import from deps
__all__ = [
    "get_db", "get_current_user", "get_optional_user", "require_admin",
    "require_can_create_workspace",
    "require_workspace_unlocked", "ensure_workspace_unlocked",
    "require_workspace_viewer", "require_workspace_editor", "require_workspace_owner",
    "require_workspace_viewer_flex", "require_workspace_editor_flex",
    "require_workspace_viewer_flex_np", "require_workspace_editor_flex_np",
    "require_user_or_mcp_token", "require_user_or_mcp_token_only", "ensure_workspace_member",
]


def get_current_user(
    token: str = Depends(oauth2_scheme),
    db: Session = Depends(get_db),
) -> User:
    payload = decode_token(token)
    if payload is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired token")

    user_id: str | None = payload.get("sub")
    if user_id is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token payload")

    user = db.get(User, user_id)
    if user is None or not user.is_active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User not found or inactive")

    return user


def get_optional_user(
    token: Optional[str] = Depends(oauth2_scheme_optional),
    db: Session = Depends(get_db),
) -> Optional[User]:
    """Returns the authenticated user if a valid Bearer token is present, otherwise None."""
    if not token:
        return None
    payload = decode_token(token)
    if payload is None:
        return None
    user_id: str | None = payload.get("sub")
    if not user_id:
        return None
    user = db.get(User, user_id)
    if user is None or not user.is_active:
        return None
    return user


def require_admin(current_user: User = Depends(get_current_user)) -> User:
    if current_user.role != "admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin access required")
    return current_user


def require_can_create_workspace(current_user: User = Depends(get_current_user)) -> User:
    """
    Gates POST /api/workspaces — repurposes the global role enum's previously
    unused "modeler" value as "can create their own workspaces", alongside
    "admin". A self-signed-up account defaults to "viewer" (see
    auth_router.signup) and has zero standing capability until an admin
    either promotes it here or adds it as a member of an existing workspace
    (see app.domain.workspace.crud.add_member) — creating an account is no
    longer, by itself, a real capability.
    """
    if current_user.role not in ("admin", "modeler"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You don't have permission to create workspaces. Ask an admin to grant you "
                   "workspace-creator access, or to add you to an existing workspace.",
        )
    return current_user


def get_active_workspace(workspace_id: str, db: Session = Depends(get_db)):
    """
    For data-serving/answer-generation endpoints only (NL-to-SQL, NL-to-Doc, MCP
    context/answer). Raises 404 if the workspace doesn't exist, 403 if it's
    archived. Management endpoints (schema/ontology/connections/documents CRUD)
    should keep using a plain existence check — an archived workspace must
    still be editable/reactivatable, just not queryable for answers.
    """
    from app.domain.workspace.crud import get_workspace
    workspace = get_workspace(db, workspace_id)
    if workspace is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workspace not found")
    if workspace.status == "archived":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This workspace is archived — reactivate it before querying.",
        )
    return workspace


def ensure_workspace_active(db: Session, workspace_id: str) -> None:
    """
    Same check as get_active_workspace, but as a plain function for callers where
    workspace_id comes from a request body or query param rather than a path
    param (e.g. MCP endpoints), so it can't be wired in as a FastAPI Depends.
    """
    from app.domain.workspace.crud import get_workspace
    workspace = get_workspace(db, workspace_id)
    if workspace is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workspace not found")
    if workspace.status == "archived":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This workspace is archived — reactivate it before querying.",
        )


def ensure_workspace_unlocked(db: Session, workspace_id: str) -> None:
    """
    Same check as require_workspace_unlocked, but as a plain function for
    callers where workspace_id comes from a request body rather than a path
    param (e.g. workspace promotion's target_workspace_id), so it can't be
    wired in as a FastAPI Depends — mirrors ensure_workspace_active.
    """
    from app.domain.workspace.crud import get_workspace
    workspace = get_workspace(db, workspace_id)
    if workspace is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workspace not found")
    if workspace.is_locked:
        raise HTTPException(
            status_code=423,
            detail="This workspace is locked for edits. Unlock it with its secret key "
                   "(POST /api/workspaces/{workspace_id}/unlock) before making changes.",
        )


def require_workspace_unlocked(workspace_id: str, db: Session = Depends(get_db)) -> None:
    """
    Write-gate for catalog/config-editing endpoints only — ontology, schema/
    tables, connections, dimensions, business rules, tribal knowledge,
    documents, and the workspace record itself. Add as a Depends(...) to every
    such POST/PUT/PATCH/DELETE handler.

    Do NOT add this to query-serving endpoints (NL-to-SQL, NL-to-Doc, MCP
    context/answer) or to day-to-day anomaly-detection operation (run-now,
    detection status/clear, registry reload) — those must keep working while
    a workspace is locked. Locking blocks edits, not questions or scheduled/
    on-demand analysis runs.
    """
    ensure_workspace_unlocked(db, workspace_id)


_ROLE_RANK = {"viewer": 0, "editor": 1, "owner": 2}


def _resolve_workspace_role(db: Session, workspace_id: str, user: User) -> str:
    """
    A global admin (User.role == "admin") bypasses membership entirely — full
    access to any workspace, matching the existing force-unlock precedent.
    Everyone else needs a WorkspaceMember row for this workspace_id.
    """
    from app.domain.workspace.crud import get_workspace, get_member_role
    if get_workspace(db, workspace_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workspace not found")
    if user.role == "admin":
        return "owner"
    role = get_member_role(db, workspace_id, user.id)
    if role is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You are not a member of this workspace")
    return role


def _require_min_role(min_role: str):
    def dep(
        workspace_id: str,
        db: Session = Depends(get_db),
        current_user: User = Depends(get_current_user),
    ) -> str:
        role = _resolve_workspace_role(db, workspace_id, current_user)
        if _ROLE_RANK[role] < _ROLE_RANK[min_role]:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Requires '{min_role}' role or higher in this workspace",
            )
        return role
    return dep


# Add as Depends(...) to every workspace-scoped endpoint (Bearer-auth routers):
# viewer for every GET, editor for every mutating endpoint, owner for
# workspace deletion/membership-management/lock-unlock. See app/api/deps.py
# usage across routers for the exact split.
require_workspace_viewer = _require_min_role("viewer")
require_workspace_editor = _require_min_role("editor")
require_workspace_owner = _require_min_role("owner")


def ensure_workspace_member(db: Session, workspace_id: str, user_id: str, min_role: str = "viewer") -> None:
    """
    Same role check as a plain function, for callers where workspace_id comes
    from a request body rather than a path param (e.g. MCP endpoints), so it
    can't be wired in as a FastAPI Depends — mirrors ensure_workspace_active.
    """
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User not found")
    role = _resolve_workspace_role(db, workspace_id, user)
    if _ROLE_RANK[role] < _ROLE_RANK[min_role]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Requires '{min_role}' role or higher in this workspace",
        )


def require_user_or_mcp_token(
    current_user: Optional[User] = Depends(get_optional_user),
    mcp_token: Optional[str] = None,
    email: Optional[str] = None,
    password: Optional[str] = None,
    db: Session = Depends(get_db),
) -> str:
    """
    Auth for endpoints called both by the frontend (Bearer JWT) and by external
    service-to-service callers. Three ways in, checked in order:
      1. Bearer token in Authorization header (frontend session)
      2. mcp_token query param (30-day token issued by POST /api/mcp/token)
      3. email + password query params (local account credentials)
    Returns the resolved user_id, or raises 401 if none resolve.
    """
    if current_user is not None:
        return str(current_user.id)
    if mcp_token:
        from app.domain.mcp.service import resolve_mcp_token
        return resolve_mcp_token(mcp_token, db)
    if email and password:
        from app.domain.mcp.service import authenticate
        return authenticate(email=email, password=password, access_token=None, db=db)
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Authentication required — provide a Bearer token, mcp_token, or email + password",
    )


def require_user_or_mcp_token_only(
    current_user: Optional[User] = Depends(get_optional_user),
    mcp_token: Optional[str] = None,
    db: Session = Depends(get_db),
) -> str:
    """
    Same as require_user_or_mcp_token, minus the email+password fallback —
    for routes meant to be called by an external service integration (an MCP
    service account), which should only ever authenticate with mcp_token/an
    sk_... API key, never a real human's password (see resolve_auth's
    docstring in app/domain/mcp/service.py for why that fallback was retired
    from the /api/mcp/* endpoints in the first place — the same reasoning
    applies here to documents/sources).
    """
    if current_user is not None:
        return str(current_user.id)
    if mcp_token:
        from app.domain.mcp.service import resolve_mcp_token
        return resolve_mcp_token(mcp_token, db)
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Authentication required — provide a Bearer token or mcp_token",
    )


def _require_min_role_flexible(min_role: str, auth_dep=require_user_or_mcp_token):
    """Same role check as _require_min_role, but for routes authenticated via
    auth_dep (default require_user_or_mcp_token: Bearer OR mcp_token OR
    email+password) instead of Bearer-only — e.g. ontology_router.py's
    public_router, or any GET using require_user_or_mcp_token directly. Pass
    auth_dep=require_user_or_mcp_token_only for routes that shouldn't accept
    a password (see require_workspace_*_flex_np below)."""
    def dep(
        workspace_id: str,
        db: Session = Depends(get_db),
        user_id: str = Depends(auth_dep),
    ) -> str:
        user = db.get(User, user_id)
        if user is None:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User not found")
        role = _resolve_workspace_role(db, workspace_id, user)
        if _ROLE_RANK[role] < _ROLE_RANK[min_role]:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Requires '{min_role}' role or higher in this workspace",
            )
        return role
    return dep


require_workspace_viewer_flex = _require_min_role_flexible("viewer")
require_workspace_editor_flex = _require_min_role_flexible("editor")
# No-password variants — documents/sources (and any other MCP-service-facing
# route) should only ever be reachable via Bearer or mcp_token/API key.
require_workspace_viewer_flex_np = _require_min_role_flexible("viewer", auth_dep=require_user_or_mcp_token_only)
require_workspace_editor_flex_np = _require_min_role_flexible("editor", auth_dep=require_user_or_mcp_token_only)
