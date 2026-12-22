from datetime import datetime
from typing import Optional

from pydantic import BaseModel

from app.domain.connection.types import DBType


class ConnectionCreate(BaseModel):
    workspace_source_id: str
    name: str
    db_type: DBType
    host: str
    port: int
    database_name: str
    username: str
    password: str
    schema_prefix: Optional[str] = None


class ConnectionUpdate(BaseModel):
    name: Optional[str] = None
    host: Optional[str] = None
    port: Optional[int] = None
    database_name: Optional[str] = None
    username: Optional[str] = None
    password: Optional[str] = None
    schema_prefix: Optional[str] = None


class ConnectionRead(BaseModel):
    id: str
    workspace_source_id: Optional[str]
    name: str
    db_type: str
    host: str
    port: str
    database_name: str
    schema_prefix: Optional[str]
    processing_status: Optional[str]
    processing_progress: Optional[float]
    error_message: Optional[str]
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class ConnectionTestRequest(BaseModel):
    db_type: DBType
    host: str
    port: int
    database_name: str
    username: str
    password: str
    schema_prefix: Optional[str] = None


class ConnectionTestResponse(BaseModel):
    success: bool
    message: str


class AddRelationshipRequest(BaseModel):
    table_name: str
    from_column: str
    to_table: str
    to_column: str
    relationship_type: str = "MANY_TO_ONE"
    relationship_label: Optional[str] = None
    join_instruction: Optional[str] = None


class UpdateRelationshipRequest(BaseModel):
    from_column: Optional[str] = None
    to_table: Optional[str] = None
    to_column: Optional[str] = None
    relationship_type: Optional[str] = None
    relationship_label: Optional[str] = None
    join_instruction: Optional[str] = None


class DeleteRelationshipRequest(BaseModel):
    table_name: str
    from_column: str
    to_table: str
    to_column: str


class BulkAddRelationshipsResponse(BaseModel):
    total: int
    created: int
    skipped: int
    errors: int
    created_relationships: list[dict] = []
    skipped_relationships: list[dict] = []
    error_details: list[dict] = []
