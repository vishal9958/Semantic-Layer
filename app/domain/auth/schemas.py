from typing import Literal, Optional

from pydantic import BaseModel, EmailStr

# Matches the DB enum on users.role — not the workspace-scoped owner/editor/
# viewer roles (a different, orthogonal dimension; see WorkspaceMember).
GlobalRole = Literal["admin", "modeler", "viewer"]


class SignupRequest(BaseModel):
    email: EmailStr
    password: Optional[str] = None
    # Only honored when the caller is already an admin (see auth_router.signup) —
    # lets an admin set the new account's role/service-account flag when
    # creating it. Ignored for the very-first-user bootstrap case (always
    # becomes "admin"). A service account is typically created with no
    # password — it authenticates via a UserApiKey instead (see
    # app/db/models/user_api_key.py).
    role: Optional[GlobalRole] = None
    is_service_account: bool = False


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class AzureLoginRequest(BaseModel):
    azure_token: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"


class UserResponse(BaseModel):
    id: str
    email: str
    role: str
    is_active: bool
    is_service_account: bool = False

    model_config = {"from_attributes": True}


class UserUpdate(BaseModel):
    """Admin-only: promote/demote a global role, or deactivate an account
    (deactivation takes effect immediately — get_current_user re-checks
    is_active from the DB on every request, not just at login)."""
    role: Optional[GlobalRole] = None
    is_active: Optional[bool] = None


class ApiKeyCreate(BaseModel):
    label: str
    expires_at: Optional[str] = None  # ISO datetime string; omit/None = never expires


class ApiKeyCreateResponse(BaseModel):
    id: str
    label: str
    api_key: str  # raw key — shown ONLY in this one response, never again
    created_at: str
    expires_at: Optional[str] = None


class ApiKeyRead(BaseModel):
    id: str
    label: str
    key_prefix: str
    created_at: str
    last_used_at: Optional[str] = None
    revoked_at: Optional[str] = None
    expires_at: Optional[str] = None
