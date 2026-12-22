from enum import Enum
from typing import Any, List, Literal, Optional

from pydantic import BaseModel


class DBType(str, Enum):
    mysql = "mysql"
    postgres = "postgresql"
    sqlserver = "sqlserver"
    fabric = "fabric"

class ColumnAnnotation(BaseModel):
    """Semantic annotation for a database column, used by NL-to-SQL engine."""
    business_alias: Optional[str] = None
    # Human-friendly output name e.g. "Net Realisation (INR/T)"

    allowed_values: List[str] = []
    # Distinct values this column can have (for categorical columns)
    # Auto-populated from sample_values during annotation

    annotation_note: Optional[str] = None
    # Any extra instruction for the LLM about this column
    # e.g. "Always use CASE WHEN for readability" or "Sum this metric"

    is_auto_generated: bool = True
    # False when user has manually edited this annotation

    annotated_at: Optional[str] = None


class ConnectionConfig(BaseModel):
    db_type: DBType
    host: str
    port: Optional[int] = None
    database: str
    username: str
    password: str
    schema_prefix: Optional[str] = None
    driver: Optional[str] = None
    encrypt: Optional[bool] = None
    trust_server_certificate: Optional[bool] = None
    authentication: Optional[str] = None


    
class ColumnInfo(BaseModel):
    name: str
    data_type: str
    is_nullable: bool = True
    is_primary_key: bool = False
    is_foreign_key: bool = False
    default_value: Optional[str] = None
    max_length: Optional[int] = None
    description: Optional[str] = None
    sample_values: List[Any] = []
    null_count: Optional[int] = None
    distinct_count: Optional[int] = None
    annotation: Optional[ColumnAnnotation] = None
    is_active: bool = True
    # False = excluded from schema text sent to NL-to-SQL context/generation (same
    # contract as TableInfo.is_active, one level down). Primary key columns cannot
    # be deactivated — enforced at the PATCH /schema/tables/{table_name} endpoint,
    # not here, since dropping a PK from the schema the LLM sees would break every
    # join/relationship reference to this table.


class RelationshipInfo(BaseModel):
    id: Optional[str] = None
    from_table: str
    from_column: str
    to_table: str
    to_column: str
    relationship_type: str = "MANY_TO_ONE"
    relationship_label: Optional[str] = None
    join_instruction: Optional[str] = None
    is_user_defined: bool = False


class TableInfo(BaseModel):
    schema_name: Optional[str] = None
    table_name: str
    full_name: str
    object_type: str = "table"  # "table" or "view"
    row_count: Optional[int] = None
    columns: List[ColumnInfo] = []
    primary_keys: List[str] = []
    foreign_keys: List[RelationshipInfo] = []
    inferred_relationships: List[RelationshipInfo] = []
    description: Optional[str] = None
    kpi_summary: Optional[str] = None
    business_domain: Optional[str] = None
    view_definition: Optional[str] = None  # SQL definition for views
    llm_processed: bool = False
    is_active: bool = True  # False = excluded from vector search and NL-to-SQL context
    source_connection_id: Optional[str] = None  # which saved connection this table came from
    grain_level: Optional[int] = None
    # Curated ordinal ranking this table's row-level granularity, coarsest = highest.
    # e.g. 0=transaction, 1=show/screen, 2=cinema-daily, 3=cinema, 4=region, 5=state.
    # Used by deterministic table resolution (app/domain/nl_to_sql/intent_extraction.py)
    # to tell "different table, same grain -> joinable" apart from "requested dimension
    # finer than this table's grain -> not joinable, must be flagged unavailable" and to
    # prefer the coarsest table when multiple survive intersection. None = not curated
    # (deterministic resolution skips grain-aware tie-breaking/checks for this table).

class LLMConfig(BaseModel):
    provider: str
    azure_api_key: Optional[str] = None
    azure_endpoint: Optional[str] = None
    azure_deployment: Optional[str] = None
    azure_api_version: Optional[str] = None
    openai_api_key: Optional[str] = None
    openai_model: Optional[str] = None
    anthropic_api_key: Optional[str] = None
    anthropic_model: Optional[str] = None
    ollama_base_url: Optional[str] = None
    ollama_model: Optional[str] = None
    
    
class SchemaChange(BaseModel):
    """Represents a detected change between stored and live schema."""
    change_id: str                                               # uuid4
    change_type: Literal[
        "new_table", "dropped_table", "new_column", "dropped_column",
        "type_changed", "constraint_changed", "probable_rename",
        "new_relationship", "dropped_relationship", "new_view", "dropped_view"
    ]
    severity: Literal["breaking", "additive", "informational"]
    table_name: str
    column_name: Optional[str] = None
    old_value: Optional[str] = None
    new_value: Optional[str] = None
    description: str                                             # human readable
    detected_at: str                                             # ISO timestamp
    status: Literal["pending", "accepted", "dismissed"] = "pending"
    rename_candidate: Optional[str] = None                       # for probable_rename
    confidence: Optional[float] = None
    
class ChangeSuggestion(BaseModel):
    suggestion_id: str
    change_id: str
    layer: Literal["table", "ontology"]
    entity_type: Literal[
        "column_description", "table_description", "term_mapping",
        "example_sql", "rule_applies", "tribal_content"
    ]
    entity_id: str
    entity_name: str
    description: str
    current_value: str
    suggested_value: str
    depends_on: Optional[str] = None
    status: Literal["pending", "approved", "rejected"] = "pending"
    reviewed_value: Optional[str] = None
    reviewed_at: Optional[str] = None
    created_at: str


class SchemaSnapshot(BaseModel):
    connection_id: str
    snapshot_taken_at: str
    last_checked_at: Optional[str] = None
    check_in_progress: bool = False
    refresh_step: Optional[str] = None
    refresh_step_detail: Optional[str] = None
    refresh_started_at: Optional[str] = None
    auto_check_enabled: bool = False
    auto_check_interval_hours: int = 24
    pending_changes: List[SchemaChange] = []
    change_history: List[SchemaChange] = []
    pending_suggestions: List[ChangeSuggestion] = []
    suggestion_history: List[ChangeSuggestion] = []