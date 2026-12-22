import uuid
from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Enum, ForeignKey, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class Workspace(Base):
    __tablename__ = "workspaces"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    owner_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    status: Mapped[str] = mapped_column(
        Enum("draft", "active", "archived", name="workspace_status"),
        nullable=False,
        default="draft",
    )
    deterministic_intent_extraction: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=None)
    # The organisation's calendar rules (fiscal-year start, timezone, week start, ...) as a JSON object validated by
    # app.domain.workspace.calendar.CalendarSettings; NULL = not configured. Served by GET /api/workspaces/{id}/calendar.
    calendar: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())

    # ── Production freeze / workspace lock ──────────────────────────────────
    # When is_locked is True, every catalog/config-editing endpoint (ontology,
    # schema/tables, connections, dimensions, business rules, tribal knowledge,
    # documents, the workspace record itself) refuses writes with a 423 until
    # someone unlocks it with the matching secret key. Query-serving endpoints
    # (NL-to-SQL, NL-to-Doc, MCP context/answer) and anomaly-detection
    # operation are intentionally NOT gated by this — see require_workspace_unlocked
    # in app/api/deps.py for the exact split. lock_secret_hash is a bcrypt hash
    # (never the plaintext key) set at lock time via app.core.security.get_password_hash.
    is_locked: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    lock_secret_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    locked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    locked_by_user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )

    # ── Promotion (dev/uat/production pipeline) ─────────────────────────────
    # environment is a plain label (frontend-facing, not itself an access-control
    # boundary — that's still WorkspaceMember roles). promoted_from_id points at
    # the source workspace this one was created from via POST .../promote (see
    # app/domain/workspace/promotion.py); NULL for a workspace nobody has ever
    # promoted into. One column is enough to find the reverse edge too: the
    # promotion "child" of a given source+environment is looked up by filtering
    # on (promoted_from_id, environment), not stored as a second column.
    environment: Mapped[str | None] = mapped_column(
        Enum("development", "uat", "production", name="workspace_environment"),
        nullable=True,
    )
    promoted_from_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("workspaces.id", ondelete="SET NULL"), nullable=True
    )

    # ── Promotion run tracking (this workspace as a promotion TARGET) ───────
    # A promotion takes minutes (copying + re-indexing many rows), so POST
    # .../promote kicks it off via BackgroundTasks and returns immediately —
    # these columns are what GET .../promote/status polls, mirroring the
    # extract/status pattern connections already use (processing_status/
    # processing_progress/processing_total/error_message on Connection; see
    # app/domain/connection/service.py's extract_selected_tables_background
    # for the exact same shape). promotion_result_json holds the full
    # WorkspacePromoteResponse (serialized) once status == "succeeded".
    promotion_status: Mapped[str | None] = mapped_column(
        Enum("running", "succeeded", "failed", name="workspace_promotion_status"),
        nullable=True,
    )
    promotion_progress: Mapped[int | None] = mapped_column(Integer, nullable=True)
    promotion_total: Mapped[int | None] = mapped_column(Integer, nullable=True)
    promotion_current_stage: Mapped[str | None] = mapped_column(String(128), nullable=True)
    promotion_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    promotion_result_json: Mapped[str | None] = mapped_column(Text, nullable=True)


class WorkspaceSource(Base):
    __tablename__ = "workspace_sources"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    workspace_id: Mapped[str] = mapped_column(String(36), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False)
    source_type: Mapped[str] = mapped_column(
        Enum("structured", "unstructured", name="workspace_source_type"),
        nullable=False,
    )
    display_name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(
        Enum("pending", "active", "error", name="workspace_source_status"),
        nullable=False,
        default="pending",
    )
    context_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    context_built_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())


class WorkspaceMember(Base):
    """
    Per-workspace membership + role — the real access-control boundary. A
    global admin (User.role == "admin") bypasses this entirely (see
    app.api.deps._resolve_workspace_role); everyone else needs a row here to
    touch a workspace at all. role is ranked viewer < editor < owner (see
    app.api.deps._ROLE_RANK) — deliberately not reusing the global User.role
    enum's "admin" value, since these are two orthogonal dimensions.
    """
    __tablename__ = "workspace_members"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    workspace_id: Mapped[str] = mapped_column(String(36), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    role: Mapped[str] = mapped_column(
        Enum("owner", "editor", "viewer", name="workspace_member_role"),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        UniqueConstraint("workspace_id", "user_id", name="uq_workspace_members_workspace_user"),
    )
