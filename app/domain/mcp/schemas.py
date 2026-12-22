from typing import Any, Dict, List, Optional
from pydantic import BaseModel


class MCPTokenRequest(BaseModel):
    email: Optional[str] = None
    password: Optional[str] = None
    access_token: Optional[str] = None


class MCPTokenResponse(BaseModel):
    mcp_token: str
    token_type: str = "bearer"
    expires_at: str
    user_id: str
    email: str
    name: str


class MCPContextRequest(BaseModel):
    workspace_id: str
    question: str
    # A session JWT (from POST /api/mcp/token) or a long-lived "sk_..." API key
    # (from POST /api/auth/users/{user_id}/api-keys) — see resolve_auth in
    # app/domain/mcp/service.py. The email+password per-call fallback that used
    # to live here was retired in favor of API keys (see that module's
    # docstring for why: a password isn't scopable/revocable the way a key is).
    mcp_token: Optional[str] = None
    document_name: Optional[str] = None
    # Unstructured-retrieval scoping — restricts document selection to only
    # this source's documents (see /context/unstructured, /context/auto).
    # Ignored by /context/structured, which has no notion of a source.
    source_id: Optional[str] = None


class MCPContextResponse(BaseModel):
    workspace_id: str
    question: str
    selected_tables: List[Dict[str, Any]] = []
    matched_terms: List[Dict[str, Any]] = []
    business_rules: List[Dict[str, Any]] = []
    matched_examples: List[Dict[str, Any]] = []
    tribal_knowledge: List[Dict[str, Any]] = []
    relationships: List[Dict[str, Any]] = []
    tables_count: int = 0
    ontology_terms_count: int = 0
    context_build_time_ms: int = 0
    cache_hit: bool = False
    timings_ms: Dict[str, Any] = {}


class ContextQuestionRequest(BaseModel):
    question: str


class StructuredContextResponse(BaseModel):
    question: str
    workspace_id: str
    structured_context: Dict[str, Any]


class UnstructuredContextResponse(BaseModel):
    question: str
    workspace_id: str
    unstructured_context: Dict[str, Any]


class AutoContextResponse(BaseModel):
    question: str
    workspace_id: str
    source_used: str
    routing_reasoning: Optional[str]
    routing_confidence: Optional[float]
    structured_context: Optional[Dict[str, Any]] = None
    unstructured_context: Optional[Dict[str, Any]] = None


class AvailableSourcesResponse(BaseModel):
    workspace_id: str
    has_structured: bool
    has_unstructured: bool
    structured_source_count: int
    unstructured_source_count: int



class DocumentSearchRequest(BaseModel):
    workspace_id: str
    query: Optional[str] = ""
    mcp_token: Optional[str] = None


class DocumentSearchResult(BaseModel):
    document_id: str
    filename: str
    source_id: str
    doc_type: Optional[str]
    page_count: Optional[int]


class DocumentSearchResponse(BaseModel):
    workspace_id: str
    query: str
    results: List[DocumentSearchResult]
