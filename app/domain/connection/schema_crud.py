import json
import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy.orm import Session

from app.db.models.graph import SchemaSnapshot as SchemaSnapshotRow
from app.domain.connection.types import SchemaSnapshot


def get_snapshot(db: Session, workspace_id: str) -> Optional[SchemaSnapshot]:
    row = db.query(SchemaSnapshotRow).filter(SchemaSnapshotRow.workspace_id == workspace_id).first()
    if row is None:
        return None
    return SchemaSnapshot(**json.loads(row.snapshot_json))


def upsert_snapshot(db: Session, workspace_id: str, snapshot: SchemaSnapshot) -> SchemaSnapshotRow:
    row = db.query(SchemaSnapshotRow).filter(SchemaSnapshotRow.workspace_id == workspace_id).first()
    payload = snapshot.model_dump_json()
    if row:
        row.snapshot_json = payload
    else:
        row = SchemaSnapshotRow(
            id=str(uuid.uuid4()),
            workspace_id=workspace_id,
            snapshot_json=payload,
        )
        db.add(row)
    db.commit()
    db.refresh(row)
    return row


def delete_snapshot(db: Session, workspace_id: str) -> None:
    row = db.query(SchemaSnapshotRow).filter(SchemaSnapshotRow.workspace_id == workspace_id).first()
    if row:
        db.delete(row)
        db.commit()


def create_baseline_snapshot(db: Session, workspace_id: str) -> SchemaSnapshot:
    """Create and persist an empty baseline snapshot for a workspace."""
    snapshot = SchemaSnapshot(
        connection_id=workspace_id,
        snapshot_taken_at=datetime.utcnow().isoformat(),
        pending_changes=[],
        change_history=[],
    )
    upsert_snapshot(db, workspace_id, snapshot)
    return snapshot


def update_change_status(
    db: Session, workspace_id: str, change_id: str, status: str
) -> Optional[SchemaSnapshot]:
    """Move a pending change to history with the given status."""
    snapshot = get_snapshot(db, workspace_id)
    if not snapshot:
        return None
    change = None
    for i, c in enumerate(snapshot.pending_changes):
        if c.change_id == change_id:
            change = snapshot.pending_changes.pop(i)
            break
    if not change:
        return None
    change.status = status
    snapshot.change_history.append(change)
    upsert_snapshot(db, workspace_id, snapshot)
    return snapshot
