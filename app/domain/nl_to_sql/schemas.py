from typing import Any, Dict, List, Optional
from pydantic import BaseModel


class NLToSQLRequest(BaseModel):
    question: str
    workspace_id: str
    connection_id: str


class ContextUsed(BaseModel):
    tables_selected: List[str] = []
    ontology_terms_matched: List[Dict[str, Any]] = []
    rules_applied: List[Dict[str, Any]] = []
    examples_used: List[Dict[str, Any]] = []
    tribal_knowledge_applied: List[Dict[str, Any]] = []


class NLToSQLResponse(BaseModel):
    question: str
    sql: str
    results: List[Dict[str, Any]] = []
    row_count: int = 0
    narrative: str = ""
    execution_error: Optional[str] = None
    context_used: ContextUsed = ContextUsed()
    attempts: int = 1
    execution_time_ms: int = 0
