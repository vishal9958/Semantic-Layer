import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class UserApiKey(Base):
    """
    A long-lived, instantly-revocable credential for machine-to-machine callers
    (typically a service account, see User.is_service_account) — replaces the
    30-day mcp_token JWT and the email+password fallback for that use case,
    neither of which can be revoked before they naturally expire/without
    invalidating every other session. Resolved by app.domain.mcp.service's
    resolve_auth: a value starting with "sk_" is looked up here instead of
    decoded as a JWT.

    Hashing is deliberately SHA-256 (fast, indexable), not bcrypt: the raw key
    is a 256-bit server-generated random token, not a human-chosen low-entropy
    password, so there's nothing to brute-force and no need for bcrypt's slow/
    salted treatment — a direct hash lookup is both secure and O(1).
    """
    __tablename__ = "user_api_keys"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    label: Mapped[str] = mapped_column(String(255), nullable=False)
    key_prefix: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    key_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)  # hex sha256, 64 chars
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
