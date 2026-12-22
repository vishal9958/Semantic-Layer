from datetime import datetime
from typing import List, Literal, Optional

from pydantic import BaseModel, ConfigDict


# ── Shared sub-model ──────────────────────────────────────────────────────────

class OntologyTableMapping(BaseModel):
    table_name: str
    schema_name: Optional[str] = None
    column_name: Optional[str] = None
    role: Optional[str] = None


# ── OntologyTerm ──────────────────────────────────────────────────────────────

class OntologyTermCreate(BaseModel):
    term: str
    category: str = "KPI"
    group_name: Optional[str] = None
    definition: str
    formula: Optional[str] = None
    condition: Optional[str] = None
    synonyms: List[str] = []
    table_mappings: List[OntologyTableMapping] = []
    notes: Optional[str] = None
    data_scope: Literal["structured", "unstructured", "both"] = "structured"
    is_active: bool = True


class OntologyTermUpdate(BaseModel):
    term: Optional[str] = None
    category: Optional[str] = None
    group_name: Optional[str] = None
    definition: Optional[str] = None
    formula: Optional[str] = None
    condition: Optional[str] = None
    synonyms: Optional[List[str]] = None
    table_mappings: Optional[List[OntologyTableMapping]] = None
    notes: Optional[str] = None
    data_scope: Optional[Literal["structured", "unstructured", "both"]] = None
    is_active: Optional[bool] = None


class OntologyTermRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    workspace_id: str
    term: str
    category: str
    group_name: Optional[str]
    definition: str
    formula: Optional[str]
    condition: Optional[str]
    synonyms: List[str]
    table_mappings: List[OntologyTableMapping]
    notes: Optional[str]
    data_scope: str
    is_active: bool
    created_at: datetime
    updated_at: datetime


# ── QueryExample ──────────────────────────────────────────────────────────────

class QueryExampleCreate(BaseModel):
    natural_language: str
    sql: str
    description: Optional[str] = None
    tags: List[str] = []
    tables_involved: List[str] = []
    is_active: bool = True


class QueryExampleUpdate(BaseModel):
    natural_language: Optional[str] = None
    sql: Optional[str] = None
    description: Optional[str] = None
    tags: Optional[List[str]] = None
    tables_involved: Optional[List[str]] = None
    is_active: Optional[bool] = None


class QueryExampleRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    workspace_id: str
    natural_language: str
    sql: str
    description: Optional[str]
    tags: List[str]
    tables_involved: List[str]
    is_active: bool
    created_at: datetime
    updated_at: datetime


# ── BusinessRule ──────────────────────────────────────────────────────────────

class BusinessRuleCreate(BaseModel):
    rule: str
    rule_type: Literal["always", "never", "prefer", "warn"] = "always"
    applies_to: List[str] = []
    data_scope: Literal["structured", "unstructured", "both"] = "structured"
    is_active: bool = True


class BusinessRuleUpdate(BaseModel):
    rule: Optional[str] = None
    rule_type: Optional[Literal["always", "never", "prefer", "warn"]] = None
    applies_to: Optional[List[str]] = None
    data_scope: Optional[Literal["structured", "unstructured", "both"]] = None
    is_active: Optional[bool] = None


class BusinessRuleRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    workspace_id: str
    rule: str
    rule_type: str
    applies_to: List[str]
    data_scope: str
    is_active: bool
    created_at: datetime
    updated_at: datetime


# ── TribalKnowledge ───────────────────────────────────────────────────────────

class TribalKnowledgeCreate(BaseModel):
    title: str
    content: str
    scope: str = "global"
    applies_to: List[str] = []
    time_range: Optional[str] = None
    added_by: Optional[str] = None
    data_scope: Literal["structured", "unstructured", "both"] = "both"
    is_active: bool = True


class TribalKnowledgeUpdate(BaseModel):
    title: Optional[str] = None
    content: Optional[str] = None
    scope: Optional[str] = None
    applies_to: Optional[List[str]] = None
    time_range: Optional[str] = None
    added_by: Optional[str] = None
    data_scope: Optional[Literal["structured", "unstructured", "both"]] = None
    is_active: Optional[bool] = None


class TribalKnowledgeRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    workspace_id: str
    title: str
    content: str
    scope: str
    applies_to: List[str]
    time_range: Optional[str]
    added_by: Optional[str]
    data_scope: str
    is_active: bool
    created_at: datetime
    updated_at: datetime
