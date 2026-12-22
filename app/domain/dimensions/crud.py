import re
import uuid
from typing import Optional

from sqlalchemy.orm import Session

from app.db.models.searchable_dimension import SearchableDimension
from app.domain.dimensions.schemas import SearchableDimensionCreate, SearchableDimensionUpdate


def slugify(label: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", label.strip().lower()).strip("_")
    return slug or "dimension"


def list_dimensions(db: Session, workspace_id: str) -> list[SearchableDimension]:
    return db.query(SearchableDimension).filter(SearchableDimension.workspace_id == workspace_id).all()


def list_active_dimensions(db: Session, workspace_id: str) -> list[SearchableDimension]:
    return (
        db.query(SearchableDimension)
        .filter(SearchableDimension.workspace_id == workspace_id, SearchableDimension.is_active == True)
        .all()
    )


def get_dimension(db: Session, workspace_id: str, dimension_id: str) -> Optional[SearchableDimension]:
    return (
        db.query(SearchableDimension)
        .filter(SearchableDimension.workspace_id == workspace_id, SearchableDimension.id == dimension_id)
        .first()
    )


def get_by_key(db: Session, workspace_id: str, key: str) -> Optional[SearchableDimension]:
    return (
        db.query(SearchableDimension)
        .filter(SearchableDimension.workspace_id == workspace_id, SearchableDimension.key == key)
        .first()
    )


def create_dimension(
    db: Session, workspace_id: str, data: SearchableDimensionCreate
) -> SearchableDimension:
    key = data.key.strip() if data.key else slugify(data.label)
    row = SearchableDimension(
        id=str(uuid.uuid4()),
        workspace_id=workspace_id,
        key=key,
        label=data.label,
        table_name=data.table_name,
        column_name=data.column_name,
        is_active=True,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def update_dimension(
    db: Session, workspace_id: str, dimension_id: str, data: SearchableDimensionUpdate
) -> Optional[SearchableDimension]:
    row = get_dimension(db, workspace_id, dimension_id)
    if row is None:
        return None
    if data.key is not None:
        row.key = data.key
    if data.label is not None:
        row.label = data.label
    if data.table_name is not None:
        row.table_name = data.table_name
    if data.column_name is not None:
        row.column_name = data.column_name
    if data.is_active is not None:
        row.is_active = data.is_active
    db.commit()
    db.refresh(row)
    return row


def delete_dimension(db: Session, workspace_id: str, dimension_id: str) -> bool:
    row = get_dimension(db, workspace_id, dimension_id)
    if row is None:
        return False
    db.delete(row)
    db.commit()
    return True
