from datetime import datetime, timedelta, timezone
from typing import Optional, Union

from fastapi import APIRouter, Cookie, Depends, HTTPException, Response, status
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, get_db, get_optional_user, require_admin
from app.core.config import settings
from app.core.security import create_access_token, create_refresh_token as make_refresh_jwt
from app.db.models.user import User
from app.domain.auth import crud
from app.domain.auth.schemas import (
    ApiKeyCreate,
    ApiKeyCreateResponse,
    ApiKeyRead,
    AzureLoginRequest,
    LoginRequest,
    SignupRequest,
    TokenResponse,
    UserResponse,
    UserUpdate,
)
from app.services.azure_token_validator import validate_azure_token

router = APIRouter(prefix="/api/auth", tags=["auth"])

_COOKIE_NAME = "refresh_token"
_COOKIE_MAX_AGE = settings.REFRESH_TOKEN_EXPIRE_DAYS * 86400


def _set_refresh_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        key=_COOKIE_NAME,
        value=token,
        httponly=True,
        secure=True,
        samesite="lax",
        max_age=_COOKIE_MAX_AGE,
    )


def _issue_tokens(db: Session, response: Response, user: User) -> TokenResponse:
    access_token = create_access_token({"sub": user.id})

    refresh_jwt = make_refresh_jwt({"sub": user.id})
    expires_at = datetime.now(timezone.utc) + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS)
    crud.create_refresh_token(db, user.id, refresh_jwt, expires_at)

    _set_refresh_cookie(response, refresh_jwt)
    return TokenResponse(access_token=access_token)


# ── Routes ────────────────────────────────────────────────────────────────────

@router.post("/signup", response_model=Union[TokenResponse, UserResponse], status_code=status.HTTP_201_CREATED)
def signup(
    body: SignupRequest,
    response: Response,
    db: Session = Depends(get_db),
    current_user: Optional[User] = Depends(get_optional_user),
):
    """
    Open self-service signup — anyone can create an account. Creating an
    account is, by itself, no longer a real capability: a self-signed-up
    account always lands as a bare global "viewer" with no workspace
    memberships, so it can't touch any existing workspace (every
    workspace-scoped endpoint 403s a non-member — see require_workspace_*
    in app/api/deps.py) and can't create its own either (POST /api/workspaces
    requires "admin" or "modeler" — see require_can_create_workspace). It
    becomes useful only once an admin does one of: promote its global role
    (PATCH /api/auth/users/{id}), or add it to an existing workspace
    (POST /api/workspaces/{id}/members).

    Two exceptions to the plain-viewer-via-self-signup rule:
    - **Bootstrap**: the very first account ever created becomes a global
      admin and is logged straight in — there's no admin yet to grant it
      anything otherwise.
    - **Admin-authenticated caller**: an admin creating an account on someone
      else's behalf may set `role`/`is_service_account` on the body (e.g. to
      pre-elevate a teammate, or create a password-less service account —
      see app/db/models/user_api_key.py). Returns the plain created record,
      not tokens, since the admin shouldn't end up "logged in as" the account
      they just created for someone else.
    """
    if crud.get_user_by_email(db, body.email):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Email already registered")

    user_count = db.query(User).count()
    is_admin_caller = current_user is not None and current_user.role == "admin"

    if user_count == 0:
        role, is_service_account = "admin", False
    elif is_admin_caller:
        role, is_service_account = (body.role or "viewer"), body.is_service_account
    else:
        role, is_service_account = "viewer", False

    if not body.password and not is_service_account:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="password is required")

    from app.core.security import get_password_hash
    hashed_password = get_password_hash(body.password) if body.password else None
    user = crud.create_user(db, body.email, hashed_password, role=role, is_service_account=is_service_account)

    if is_admin_caller:
        return UserResponse.model_validate(user)
    return _issue_tokens(db, response, user)


@router.post("/login", response_model=TokenResponse)
def login(body: LoginRequest, response: Response, db: Session = Depends(get_db)):
    user = crud.authenticate_user(db, body.email, body.password)
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials")
    return _issue_tokens(db, response, user)


@router.post("/login/form", response_model=TokenResponse, include_in_schema=False)
def login_form(
    response: Response,
    form: OAuth2PasswordRequestForm = Depends(),
    db: Session = Depends(get_db),
):
    """OAuth2 password-flow endpoint used by Swagger UI Authorize dialog."""
    user = crud.authenticate_user(db, form.username, form.password)
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials")
    return _issue_tokens(db, response, user)


@router.post("/login/azure", response_model=TokenResponse)
def login_azure(body: AzureLoginRequest, response: Response, db: Session = Depends(get_db)):
    """
    Does NOT auto-provision new accounts on a first SSO login — an admin must
    create the account first (POST /signup), matching the same "who can get
    an account" gate as local signup. A recognized Azure token whose email
    matches an existing account links its oid to that account (so future
    logins resolve directly via azure_oid); no matching account is a 403.
    """
    claims = validate_azure_token(body.azure_token)
    user = crud.get_user_by_azure_oid(db, claims["oid"])
    if user is None:
        email = claims.get("email") or claims.get("preferred_username", "")
        user = crud.get_user_by_email(db, email)
        if user is None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="No account found for this email — ask an admin to create one first.",
            )
        user = crud.link_azure_oid(db, user.id, claims["oid"])
    if not user.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Account is deactivated.")
    return _issue_tokens(db, response, user)


@router.post("/refresh", response_model=TokenResponse)
def refresh(
    response: Response,
    db: Session = Depends(get_db),
    refresh_token: str | None = Cookie(default=None, alias=_COOKIE_NAME),
):
    if refresh_token is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing refresh token")

    record = crud.get_refresh_token(db, refresh_token)
    now = datetime.now(timezone.utc)

    if (
        record is None
        or record.is_revoked
        or record.expires_at.replace(tzinfo=timezone.utc) < now
    ):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Refresh token invalid or expired")

    user = db.get(User, record.user_id)
    if user is None or not user.is_active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User not found or inactive")

    # No separate revoke here — _issue_tokens -> create_refresh_token deletes
    # this user's existing row(s) (this one included) before inserting the
    # replacement, so rotation and cleanup happen in one step.
    return _issue_tokens(db, response, user)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(
    response: Response,
    db: Session = Depends(get_db),
    refresh_token: str | None = Cookie(default=None, alias=_COOKIE_NAME),
):
    if refresh_token:
        crud.revoke_refresh_token(db, refresh_token)
    response.delete_cookie(_COOKIE_NAME)


@router.get("/me", response_model=UserResponse)
def me(current_user: User = Depends(get_current_user)):
    return current_user


# ── User management (admin-only — global role management) ────────────────────

@router.get("/users", response_model=list[UserResponse], dependencies=[Depends(require_admin)])
def list_users(db: Session = Depends(get_db)):
    return crud.list_users(db)


@router.patch("/users/{user_id}", response_model=UserResponse, dependencies=[Depends(require_admin)])
def update_user(user_id: str, body: UserUpdate, db: Session = Depends(get_db)):
    """Promote/demote a global role, or deactivate an account. Deactivation
    takes effect immediately — get_current_user re-checks is_active from the
    DB on every request, not just at login."""
    user = crud.get_user_by_id(db, user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    if body.role is not None:
        user = crud.update_user_role(db, user_id, body.role)
    if body.is_active is not None:
        user = crud.set_user_active(db, user_id, body.is_active)
    return user


# ── Service-account API keys (admin-only issuance/revocation) ────────────────

@router.post(
    "/users/{user_id}/api-keys", response_model=ApiKeyCreateResponse,
    status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_admin)],
)
def create_api_key(user_id: str, body: ApiKeyCreate, db: Session = Depends(get_db)):
    """Mints a long-lived key for machine-to-machine callers (typically a
    service account) — replaces the mcp_token JWT / email+password fallback
    for that use case (see app/domain/mcp/service.py's resolve_auth). The raw
    key is returned ONLY in this response; only its hash is ever stored."""
    if crud.get_user_by_id(db, user_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    expires_at = datetime.fromisoformat(body.expires_at) if body.expires_at else None
    raw_key, row = crud.create_api_key(db, user_id, body.label, expires_at)
    return ApiKeyCreateResponse(
        id=row.id,
        label=row.label,
        api_key=raw_key,
        created_at=row.created_at.isoformat(),
        expires_at=row.expires_at.isoformat() if row.expires_at else None,
    )


@router.get("/users/{user_id}/api-keys", response_model=list[ApiKeyRead], dependencies=[Depends(require_admin)])
def list_api_keys(user_id: str, db: Session = Depends(get_db)):
    rows = crud.list_api_keys(db, user_id)
    return [
        ApiKeyRead(
            id=r.id, label=r.label, key_prefix=r.key_prefix,
            created_at=r.created_at.isoformat(),
            last_used_at=r.last_used_at.isoformat() if r.last_used_at else None,
            revoked_at=r.revoked_at.isoformat() if r.revoked_at else None,
            expires_at=r.expires_at.isoformat() if r.expires_at else None,
        )
        for r in rows
    ]


@router.delete(
    "/users/{user_id}/api-keys/{key_id}", status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_admin)],
)
def revoke_api_key(user_id: str, key_id: str, db: Session = Depends(get_db)):
    """Revocation takes effect on the very next request — unlike a JWT, this
    key is checked against the database on every use."""
    crud.revoke_api_key(db, user_id, key_id)
