import json
import uuid
from typing import Optional

from sqlalchemy.orm import Session

from app.db.models.connection import Connection, DbTable
from app.db.models.workspace import WorkspaceSource
from app.domain.connection.schemas import ConnectionCreate, ConnectionUpdate
from app.domain.connection.types import TableInfo


def create_connection(db: Session, data: ConnectionCreate) -> Connection:
    connection = Connection(
        id=str(uuid.uuid4()),
        workspace_source_id=data.workspace_source_id,
        name=data.name,
        db_type=data.db_type.value,
        host=data.host,
        port=str(data.port),
        database_name=data.database_name,
        username=data.username,
        password=data.password,
        schema_prefix=data.schema_prefix,
        processing_status="pending",
    )
    db.add(connection)
    db.commit()
    db.refresh(connection)
    return connection


def get_connection(db: Session, connection_id: str) -> Connection | None:
    return db.get(Connection, connection_id)


def get_connection_by_workspace_source(db: Session, workspace_source_id: str) -> Connection | None:
    return db.query(Connection).filter(
        Connection.workspace_source_id == workspace_source_id
    ).first()


def list_connections(db: Session, workspace_id: str) -> list[Connection]:
    return (
        db.query(Connection)
        .join(WorkspaceSource, Connection.workspace_source_id == WorkspaceSource.id)
        .filter(WorkspaceSource.workspace_id == workspace_id)
        .all()
    )


def update_connection(db: Session, connection_id: str, data: ConnectionUpdate) -> Connection:
    connection = db.get(Connection, connection_id)
    for field, value in data.model_dump(exclude_unset=True).items():
        setattr(connection, field, str(value) if field == "port" and value is not None else value)
    db.commit()
    db.refresh(connection)
    return connection


def delete_connection(db: Session, connection_id: str) -> None:
    connection = db.get(Connection, connection_id)
    if connection:
        db.delete(connection)
        db.commit()


# ── DbTable persistence ───────────────────────────────────────────────────────

def upsert_db_table(db: Session, connection_id: str, workspace_id: str, table: TableInfo) -> DbTable:
    """Insert or replace a single TableInfo row keyed on (connection_id, table_name, schema_name)."""
    existing = (
        db.query(DbTable)
        .filter(
            DbTable.connection_id == connection_id,
            DbTable.table_name == table.table_name,
            DbTable.schema_name == table.schema_name,
        )
        .first()
    )
    payload = table.model_dump()
    if existing:
        existing.table_info_json = json.dumps(payload)
        existing.table_type = table.object_type
        existing.is_active = table.is_active
        db.commit()
        db.refresh(existing)
        return existing

    row = DbTable(
        id=str(uuid.uuid4()),
        connection_id=connection_id,
        workspace_id=workspace_id,
        table_name=table.table_name,
        schema_name=table.schema_name,
        table_type=table.object_type,
        table_info_json=json.dumps(payload),
        is_active=table.is_active,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def bulk_upsert_db_tables(
    db: Session, connection_id: str, workspace_id: str, tables: list[TableInfo]
) -> list[DbTable]:
    return [upsert_db_table(db, connection_id, workspace_id, t) for t in tables]


def list_db_tables_by_workspace(db: Session, workspace_id: str) -> list[DbTable]:
    return db.query(DbTable).filter(DbTable.workspace_id == workspace_id).all()


def list_db_tables(db: Session, connection_id: str, workspace_id: str) -> list[DbTable]:
    return (
        db.query(DbTable)
        .filter(DbTable.connection_id == connection_id, DbTable.workspace_id == workspace_id)
        .all()
    )


def get_db_table(db: Session, connection_id: str, table_name: str) -> DbTable | None:
    # check if the table_name has schema prefix, if yes, then split it and use the schema_name to filter, otherwise use the default schema_name
    if "." in table_name:
        schema_name, table_name = table_name.split(".", 1)
    else:
        schema_name = None
    return (
        db.query(DbTable)
        .filter(
            DbTable.connection_id == connection_id,
            DbTable.table_name == table_name,
            DbTable.schema_name == schema_name,
        )
        .first()
    )


def deserialize_db_table(row: DbTable) -> TableInfo:
    return TableInfo(**json.loads(row.table_info_json))


def delete_db_table(db: Session, connection_id: str, table_name: str) -> None:
    row = get_db_table(db, connection_id, table_name)
    if row:
        db.delete(row)
        db.commit()


def count_db_tables(db: Session, connection_id: str) -> int:
    return db.query(DbTable).filter(DbTable.connection_id == connection_id).count()


def update_processing_status(
    db: Session,
    connection_id: str,
    status: str,
    progress: Optional[float] = None,
    total: Optional[int] = None,
    error: Optional[str] = None,
) -> Connection:
    connection = db.get(Connection, connection_id)
    connection.processing_status = status
    if progress is not None:
        connection.processing_progress = progress
    if total is not None:
        connection.processing_total = total
    if error is not None:
        connection.error_message = error
    db.commit()
    db.refresh(connection)
    return connection
