import hashlib
import secrets
import uuid
from datetime import datetime, timezone

from fastapi import HTTPException, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.security import verify_password
from app.db.models.token import RefreshToken
from app.db.models.user import User
from app.db.models.user_api_key import UserApiKey


def get_user_by_id(db: Session, user_id: str) -> User | None:
    return db.get(User, user_id)


def get_user_by_email(db: Session, email: str) -> User | None:
    return db.query(User).filter(User.email == email).first()


def get_user_by_azure_oid(db: Session, oid: str) -> User | None:
    return db.query(User).filter(User.azure_oid == oid).first()


def create_user(
    db: Session,
    email: str,
    hashed_password: str | None,
    role: str = "viewer",
    is_service_account: bool = False,
) -> User:
    """
    No creation-key gate — account creation is authorized at the router level
    (admin-only, with a one-time bootstrap exception for the very first user;
    see auth_router.signup). hashed_password may be None for a service
    account, which authenticates via a UserApiKey instead of a password.
    """
    user = User(
        id=str(uuid.uuid4()),
        email=email,
        hashed_password=hashed_password,
        role=role,
        is_active=True,
        is_service_account=is_service_account,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def link_azure_oid(db: Session, user_id: str, oid: str) -> User:
    """Link an Azure AD object id to an existing, pre-provisioned account on
    first successful SSO login. Does NOT create new accounts — see
    auth_router.login_azure for the "no account = 403" gate this supports."""
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    user.azure_oid = oid
    db.commit()
    db.refresh(user)
    return user


def set_user_active(db: Session, user_id: str, is_active: bool) -> User:
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    user.is_active = is_active
    db.commit()
    db.refresh(user)
    return user


def list_users(db: Session) -> list[User]:
    return db.query(User).order_by(User.created_at).all()


def authenticate_user(db: Session, email: str, password: str) -> User | None:
    user = get_user_by_email(db, email)
    if user is None or user.hashed_password is None:
        return None
    if not verify_password(password, user.hashed_password):
        return None
    if not user.is_active:
        return None
    return user


def create_refresh_token(
    db: Session, user_id: str, token: str, expires_at: datetime
) -> RefreshToken:
    """
    Exactly one refresh token row per user, always — not "at most one active
    one with old ones kept around revoked", which is how this used to accrue
    unbounded history (one real user had 117 rows). Every login/refresh
    deletes the user's prior row(s) outright and inserts the new one, and
    `refresh_tokens.user_id` carries a DB-level UNIQUE constraint as a
    backstop against a concurrent-request race duplicating this.
    """
    db.query(RefreshToken).filter(RefreshToken.user_id == user_id).delete(synchronize_session=False)
    refresh_token = RefreshToken(
        id=str(uuid.uuid4()),
        user_id=user_id,
        token=token,
        expires_at=expires_at,
        is_revoked=False,
    )
    db.add(refresh_token)
    try:
        db.commit()
    except IntegrityError:
        # Lost a race with a concurrent login/refresh for the same user (the
        # UNIQUE constraint on user_id caught it) — fall back to updating
        # that row in place so this call still ends with exactly one row.
        db.rollback()
        existing = db.query(RefreshToken).filter(RefreshToken.user_id == user_id).first()
        existing.id = str(uuid.uuid4())
        existing.token = token
        existing.expires_at = expires_at
        existing.is_revoked = False
        db.commit()
        db.refresh(existing)
        return existing
    db.refresh(refresh_token)
    return refresh_token


def revoke_refresh_token(db: Session, token: str) -> None:
    """Logout/rotation ends the session — delete the row rather than flagging
    it, so it doesn't linger as dead history (see create_refresh_token)."""
    db.query(RefreshToken).filter(RefreshToken.token == token).delete(synchronize_session=False)
    db.commit()


def get_refresh_token(db: Session, token: str) -> RefreshToken | None:
    return db.query(RefreshToken).filter(RefreshToken.token == token).first()


def update_user_role(db: Session, user_id: str, role: str) -> User:
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    user.role = role
    db.commit()
    db.refresh(user)
    return user


# ── API keys (long-lived, revocable — replaces mcp_token/password for
#    machine-to-machine callers; see app/db/models/user_api_key.py) ──────────

def create_api_key(
    db: Session, user_id: str, label: str, expires_at: datetime | None = None,
) -> tuple[str, UserApiKey]:
    """Returns (raw_key, row) — raw_key is shown to the caller exactly once
    here; only its SHA-256 hash is ever persisted."""
    raw_key = "sk_" + secrets.token_urlsafe(32)
    key_hash = hashlib.sha256(raw_key.encode()).hexdigest()
    row = UserApiKey(
        id=str(uuid.uuid4()),
        user_id=user_id,
        label=label,
        key_prefix=raw_key[:10],
        key_hash=key_hash,
        expires_at=expires_at,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return raw_key, row


def list_api_keys(db: Session, user_id: str) -> list[UserApiKey]:
    return (
        db.query(UserApiKey)
        .filter(UserApiKey.user_id == user_id)
        .order_by(UserApiKey.created_at)
        .all()
    )


def revoke_api_key(db: Session, user_id: str, key_id: str) -> None:
    row = (
        db.query(UserApiKey)
        .filter(UserApiKey.id == key_id, UserApiKey.user_id == user_id)
        .first()
    )
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="API key not found")
    row.revoked_at = datetime.now(timezone.utc)
    db.commit()


def resolve_api_key(db: Session, raw_key: str) -> str | None:
    """
    Returns the owning user_id if raw_key is a valid, non-revoked, non-expired
    key AND its owning account is still active; None otherwise. Deactivating
    a service account must actually cut off its API key immediately — an
    unrevoked-but-valid key for a deactivated account is exactly the gap this
    check closes. Bumps last_used_at on success.
    """
    key_hash = hashlib.sha256(raw_key.encode()).hexdigest()
    row = db.query(UserApiKey).filter(UserApiKey.key_hash == key_hash).first()
    if row is None or row.revoked_at is not None:
        return None
    if row.expires_at is not None and row.expires_at.replace(tzinfo=timezone.utc) < datetime.now(timezone.utc):
        return None
    user = db.get(User, row.user_id)
    if user is None or not user.is_active:
        return None
    row.last_used_at = datetime.now(timezone.utc)
    db.commit()
    return row.user_id
