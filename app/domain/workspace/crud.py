import logging
import uuid
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.db.models.user import User
from app.db.models.workspace import Workspace, WorkspaceMember, WorkspaceSource
from app.domain.workspace.schemas import (
    WorkspaceCreate,
    WorkspaceSourceCreate,
    WorkspaceSourceUpdate,
    WorkspaceUpdate,
)

logger = logging.getLogger(__name__)


def create_workspace(db: Session, owner_id: str, data: WorkspaceCreate) -> Workspace:
    workspace = Workspace(
        id=str(uuid.uuid4()),
        name=data.name,
        description=data.description,
        owner_id=owner_id,
        status="draft",
        deterministic_intent_extraction=(
            True if data.deterministic_intent_extraction is None else data.deterministic_intent_extraction
        ),
        environment=data.environment,
    )
    db.add(workspace)
    db.add(WorkspaceMember(
        id=str(uuid.uuid4()),
        workspace_id=workspace.id,
        user_id=owner_id,
        role="owner",
    ))
    db.commit()
    db.refresh(workspace)
    return workspace


def get_workspace(db: Session, workspace_id: str) -> Workspace | None:
    return db.get(Workspace, workspace_id)


def get_workspace_flags(db: Session, workspace_id: str) -> dict:
    """
    Resolves effective feature flags for a workspace. If a flag is not explicitly
    set on the workspace (is None), it falls back to the global environment settings.
    """
    from app.core.config import settings
    ws = get_workspace(db, workspace_id)
    return {
        "deterministic_intent_extraction": (
            ws.deterministic_intent_extraction
            if ws and ws.deterministic_intent_extraction is not None
            else settings.DETERMINISTIC_INTENT_EXTRACTION
        ),
    }


def list_workspaces(db: Session, owner_id: str) -> list[Workspace]:
    return db.query(Workspace).filter(Workspace.owner_id == owner_id).all()


def list_workspaces_for_user(db: Session, user: User) -> list[Workspace]:
    """Every workspace this user can access: all of them for a global admin
    (bypass), otherwise only workspaces they have a WorkspaceMember row in."""
    if user.role == "admin":
        return db.query(Workspace).all()
    return (
        db.query(Workspace)
        .join(WorkspaceMember, WorkspaceMember.workspace_id == Workspace.id)
        .filter(WorkspaceMember.user_id == user.id)
        .all()
    )


# ── Workspace membership (access control) ───────────────────────────────────

def get_member_role(db: Session, workspace_id: str, user_id: str) -> str | None:
    member = (
        db.query(WorkspaceMember)
        .filter(WorkspaceMember.workspace_id == workspace_id, WorkspaceMember.user_id == user_id)
        .first()
    )
    return member.role if member else None


def list_members(db: Session, workspace_id: str) -> list[dict]:
    rows = (
        db.query(WorkspaceMember, User.email)
        .join(User, User.id == WorkspaceMember.user_id)
        .filter(WorkspaceMember.workspace_id == workspace_id)
        .all()
    )
    return [
        {
            "id": m.id,
            "workspace_id": m.workspace_id,
            "user_id": m.user_id,
            "email": email,
            "role": m.role,
            "created_at": m.created_at,
        }
        for m, email in rows
    ]


def add_member(db: Session, workspace_id: str, email: str, role: str) -> dict:
    """Add (or update the role of) an existing user as a member of this
    workspace. Raises ValueError('user_not_found') if no account exists for
    that email — per the confirmed "existing accounts only" decision."""
    user = db.query(User).filter(User.email == email).first()
    if user is None:
        raise ValueError("user_not_found")

    member = (
        db.query(WorkspaceMember)
        .filter(WorkspaceMember.workspace_id == workspace_id, WorkspaceMember.user_id == user.id)
        .first()
    )
    if member is None:
        member = WorkspaceMember(
            id=str(uuid.uuid4()), workspace_id=workspace_id, user_id=user.id, role=role,
        )
        db.add(member)
    else:
        member.role = role
    db.commit()
    db.refresh(member)
    return {
        "id": member.id, "workspace_id": member.workspace_id, "user_id": member.user_id,
        "email": user.email, "role": member.role, "created_at": member.created_at,
    }


def _count_owners(db: Session, workspace_id: str, exclude_member_id: str | None = None) -> int:
    q = db.query(WorkspaceMember).filter(
        WorkspaceMember.workspace_id == workspace_id, WorkspaceMember.role == "owner",
    )
    if exclude_member_id:
        q = q.filter(WorkspaceMember.id != exclude_member_id)
    return q.count()


def update_member_role(db: Session, workspace_id: str, member_id: str, role: str) -> dict:
    member = (
        db.query(WorkspaceMember)
        .filter(WorkspaceMember.id == member_id, WorkspaceMember.workspace_id == workspace_id)
        .first()
    )
    if member is None:
        raise LookupError("member_not_found")
    if member.role == "owner" and role != "owner" and _count_owners(db, workspace_id, exclude_member_id=member.id) == 0:
        raise ValueError("last_owner")
    member.role = role
    db.commit()
    db.refresh(member)
    user = db.get(User, member.user_id)
    return {
        "id": member.id, "workspace_id": member.workspace_id, "user_id": member.user_id,
        "email": user.email if user else "", "role": member.role, "created_at": member.created_at,
    }


def remove_member(db: Session, workspace_id: str, member_id: str) -> None:
    member = (
        db.query(WorkspaceMember)
        .filter(WorkspaceMember.id == member_id, WorkspaceMember.workspace_id == workspace_id)
        .first()
    )
    if member is None:
        raise LookupError("member_not_found")
    if member.role == "owner" and _count_owners(db, workspace_id, exclude_member_id=member.id) == 0:
        raise ValueError("last_owner")
    db.delete(member)
    db.commit()


def link_promotion_source(db: Session, target_workspace_id: str, source_workspace_id: str, environment: str) -> Workspace:
    """Record that `target_workspace_id` was created/adopted as the promotion
    target of `source_workspace_id` for `environment` — see
    app/domain/workspace/promotion.py. Idempotent: calling it again with the
    same source/environment on an already-linked target is a no-op in effect."""
    workspace = db.get(Workspace, target_workspace_id)
    workspace.promoted_from_id = source_workspace_id
    workspace.environment = environment
    db.commit()
    db.refresh(workspace)
    return workspace


def update_promotion_status(
    db: Session,
    workspace_id: str,
    status: str,
    progress: int | None = None,
    total: int | None = None,
    current_stage: str | None = None,
    error: str | None = None,
    result_json: str | None = None,
) -> Workspace:
    """Updates this workspace's promotion-run tracking columns (it as a
    promotion TARGET) — polled by GET .../promote/status. Mirrors
    app.domain.connection.crud.update_processing_status's shape exactly.
    `error`/`result_json` are only set when explicitly passed (not cleared by
    omission) except at the very start of a run, where the router/promotion
    module passes error="" and result_json="" itself to reset stale values
    from a previous run — see promotion.py's _start_promotion."""
    workspace = db.get(Workspace, workspace_id)
    workspace.promotion_status = status
    if progress is not None:
        workspace.promotion_progress = progress
    if total is not None:
        workspace.promotion_total = total
    if current_stage is not None:
        workspace.promotion_current_stage = current_stage
    if error is not None:
        workspace.promotion_error = error or None
    if result_json is not None:
        workspace.promotion_result_json = result_json or None
    db.commit()
    db.refresh(workspace)
    return workspace


def get_promotion_target(db: Session, source_workspace_id: str, environment: str) -> Workspace | None:
    """The existing workspace (if any) previously promoted-into from this
    source for this environment — reused on repeat promotions instead of
    creating a new target each time."""
    return (
        db.query(Workspace)
        .filter(Workspace.promoted_from_id == source_workspace_id, Workspace.environment == environment)
        .first()
    )


def update_workspace(db: Session, workspace_id: str, data: WorkspaceUpdate) -> Workspace:
    workspace = db.get(Workspace, workspace_id)
    for field, value in data.model_dump(exclude_unset=True).items():
        setattr(workspace, field, value)
    db.commit()
    db.refresh(workspace)
    return workspace


def get_calendar(db: Session, workspace_id: str) -> dict | None:
    """The workspace's stored calendar object, or None when none is configured."""
    workspace = db.get(Workspace, workspace_id)
    return workspace.calendar if workspace is not None else None


def set_calendar(db: Session, workspace_id: str, calendar: dict | None) -> dict | None:
    """Stores (or, with None, clears) the workspace's calendar. A NEW dict is assigned: SQLAlchemy does not see an
    in-place change of a JSON column."""
    workspace = db.get(Workspace, workspace_id)
    workspace.calendar = dict(calendar) if calendar is not None else None
    db.commit()
    db.refresh(workspace)
    return workspace.calendar


def _cascade_delete_source_children(db: Session, source: WorkspaceSource, workspace_id: str) -> None:
    """
    Delete everything tied to one source, before the WorkspaceSource row itself
    is deleted. Structured sources own a Connection (+ its DbTable rows, which
    cascade at the DB level via ondelete="CASCADE" on DbTable.connection_id).
    Unstructured sources own Documents (+ profiles/tables/blobs/chunks).
    """
    if source.source_type == "unstructured":
        from app.domain.document import crud as doc_crud
        from app.domain.document.service import delete_document_blobs_and_chunks

        docs = doc_crud.list_documents_in_source(db, source.id)
        for doc in docs:
            delete_document_blobs_and_chunks(db, workspace_id, doc.id)
            profile = doc_crud.get_profile(db, doc.id)
            if profile:
                db.delete(profile)
            for tbl in doc_crud.list_document_tables(db, doc.id):
                db.delete(tbl)
            db.delete(doc)
    elif source.source_type == "structured":
        from app.domain.connection import crud as conn_crud
        from app.core.config import settings
        from app.search.client import azure_search_client

        connection = conn_crud.get_connection_by_workspace_source(db, source.id)
        if connection:
            # DbTable rows cascade automatically at the DB level (ondelete="CASCADE"
            # on connection_id FK) — but their Azure Search table-descriptions docs
            # don't, so purge those explicitly (best-effort, non-fatal).
            try:
                azure_search_client.delete_by_filter(
                    settings.AZURE_SEARCH_TABLE_DESCRIPTIONS_INDEX,
                    f"workspace_id eq '{workspace_id}'",
                )
            except Exception as e:
                logger.warning(f"Azure Search table cleanup failed: {e}")
            db.delete(connection)


def _cascade_delete_workspace_scoped_rows(db: Session, workspace_id: str) -> None:
    """
    Delete rows in tables that reference workspace_id as a plain string column
    (no DB-level foreign key / cascade exists for these), so nothing is left
    orphaned when a workspace is deleted. Also purges the matching Azure Search
    documents (ontology terms/rules/tribal/examples are all indexed per-workspace).
    """
    from app.db.models.anomaly import (
        AnomalyDetection, AnomalyPipeline, AnomalySchedule, AnomalySessionSummary,
    )
    from app.db.models.graph import SchemaSnapshot
    from app.db.models.ontology import (
        BusinessRuleModel, OntologyTermModel, QueryExampleModel, TribalKnowledgeModel,
    )
    from app.db.models.why_rules import WhyRule
    from app.db.models.searchable_dimension import SearchableDimension

    for model in (
        AnomalyDetection, AnomalySessionSummary, AnomalySchedule, AnomalyPipeline,
        WhyRule,
        OntologyTermModel, BusinessRuleModel, TribalKnowledgeModel, QueryExampleModel,
        SchemaSnapshot,
        SearchableDimension,
    ):
        db.query(model).filter(model.workspace_id == workspace_id).delete(synchronize_session=False)

    purge_workspace_search_indexes(workspace_id)


def purge_workspace_search_indexes(workspace_id: str) -> None:
    """Best-effort cleanup of every Azure Search index that's scoped by workspace_id."""
    from app.core.config import settings
    from app.search.client import azure_search_client

    filter_expr = f"workspace_id eq '{workspace_id}'"
    indexes = (
        settings.AZURE_SEARCH_ONTOLOGY_TERMS_INDEX,
        settings.AZURE_SEARCH_BUSINESS_RULES_INDEX,
        settings.AZURE_SEARCH_TRIBAL_KNOWLEDGE_INDEX,
        settings.AZURE_SEARCH_QUERY_EXAMPLES_INDEX,
    )
    for index_name in indexes:
        try:
            azure_search_client.delete_by_filter(index_name, filter_expr)
        except Exception as e:
            logger.warning(f"Azure Search cleanup failed for index '{index_name}': {e}")


def delete_workspace(db: Session, workspace_id: str) -> None:
    workspace = db.get(Workspace, workspace_id)
    if not workspace:
        return

    # Clean up each source's children (Connection/DbTable, Documents/profiles/tables).
    # Do NOT explicitly db.delete(source) here: WorkspaceSource.workspace_id already
    # has ondelete="CASCADE" to workspaces.id, so deleting the workspace below removes
    # these rows at the DB level. Deleting them explicitly too raced that cascade and
    # produced "DELETE expected to delete 1 row(s); 0 were matched" warnings.
    for source in list_sources(db, workspace_id):
        _cascade_delete_source_children(db, source, workspace_id)

    _cascade_delete_workspace_scoped_rows(db, workspace_id)

    db.delete(workspace)
    db.commit()


def update_workspace_status(db: Session, workspace_id: str, status: str) -> Workspace:
    workspace = db.get(Workspace, workspace_id)
    workspace.status = status
    db.commit()
    db.refresh(workspace)
    return workspace


# ── Workspace lock (production freeze) ──────────────────────────────────────

def lock_workspace(db: Session, workspace_id: str, secret_key: str, locked_by_user_id: str) -> Workspace:
    """
    Set/engage the lock with a caller-chosen secret key. Refuses to run while
    already locked — rotating the key requires unlocking first (with the old
    key, or an admin force-unlock), so a second logged-in user can't silently
    re-lock with a different key and bypass whoever locked it first.
    """
    from app.core.security import get_password_hash

    workspace = db.get(Workspace, workspace_id)
    if workspace.is_locked:
        raise ValueError("already_locked")
    workspace.lock_secret_hash = get_password_hash(secret_key)
    workspace.is_locked = True
    workspace.locked_at = datetime.now(timezone.utc)
    workspace.locked_by_user_id = locked_by_user_id
    db.commit()
    db.refresh(workspace)
    return workspace


def unlock_workspace(db: Session, workspace_id: str, secret_key: str) -> Workspace:
    """Unlock with the matching secret key. Raises ValueError('not_locked') or
    ValueError('bad_secret') for the router to map to the right HTTP status."""
    from app.core.security import verify_password

    workspace = db.get(Workspace, workspace_id)
    if not workspace.is_locked:
        raise ValueError("not_locked")
    if not workspace.lock_secret_hash or not verify_password(secret_key, workspace.lock_secret_hash):
        raise ValueError("bad_secret")
    workspace.is_locked = False
    workspace.lock_secret_hash = None
    workspace.locked_at = None
    workspace.locked_by_user_id = None
    db.commit()
    db.refresh(workspace)
    return workspace


def force_unlock_workspace(db: Session, workspace_id: str) -> Workspace:
    """Admin break-glass recovery when the secret key is lost — bypasses the
    secret check entirely. Gate this at the router with require_admin."""
    workspace = db.get(Workspace, workspace_id)
    workspace.is_locked = False
    workspace.lock_secret_hash = None
    workspace.locked_at = None
    workspace.locked_by_user_id = None
    db.commit()
    db.refresh(workspace)
    return workspace


def add_source(db: Session, workspace_id: str, data: WorkspaceSourceCreate) -> WorkspaceSource:
    source = WorkspaceSource(
        id=str(uuid.uuid4()),
        workspace_id=workspace_id,
        source_type=data.source_type,
        display_name=data.display_name,
        description=data.description,
        status="active" if data.source_type == "unstructured" else "pending",
    )
    db.add(source)
    db.commit()
    db.refresh(source)
    return source


def get_source(db: Session, source_id: str) -> WorkspaceSource | None:
    return db.get(WorkspaceSource, source_id)


def list_sources(db: Session, workspace_id: str) -> list[WorkspaceSource]:
    return db.query(WorkspaceSource).filter(WorkspaceSource.workspace_id == workspace_id).all()


def update_source(db: Session, source_id: str, data: WorkspaceSourceUpdate) -> WorkspaceSource:
    source = db.get(WorkspaceSource, source_id)
    for field, value in data.model_dump(exclude_unset=True).items():
        setattr(source, field, value)
    db.commit()
    db.refresh(source)
    return source


def delete_source(db: Session, source_id: str) -> None:
    source = db.get(WorkspaceSource, source_id)
    if not source:
        return
    _cascade_delete_source_children(db, source, source.workspace_id)
    db.delete(source)
    db.commit()


def update_source_context(db: Session, source_id: str, summary: str) -> WorkspaceSource:
    source = db.get(WorkspaceSource, source_id)
    source.context_summary = summary
    source.context_built_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(source)
    return source
