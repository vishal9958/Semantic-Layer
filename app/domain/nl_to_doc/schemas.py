from typing import Dict, List, Optional

from pydantic import BaseModel


class NLToDocRequest(BaseModel):
    question: str
    workspace_id: str
    document_name: Optional[str] = None


class CitationNavigation(BaseModel):
    type: str
    anchor: Optional[str]


class RetrievalMeta(BaseModel):
    docs_selected: int
    chunks_retrieved: int
    tables_retrieved: int
    doc_selection_scores: Dict[str, float]


class KPIItem(BaseModel):
    id: str
    term: str
    category: str
    definition: str
    formula: Optional[str]
    condition: Optional[str]


class BusinessRuleItem(BaseModel):
    id: str
    rule: str
    rule_type: str


class TribalKnowledgeItem(BaseModel):
    id: str
    title: str
    content: str
    scope: str


class SemanticContext(BaseModel):
    kpis: List[KPIItem]
    rules: List[BusinessRuleItem]
    tribal: List[TribalKnowledgeItem]


class DocumentItem(BaseModel):
    document_id: str
    filename: str
    source_id: Optional[str]
    combined_score: float
    doc_type: Optional[str]
    topics: List[str]
    summary: str


class ChunkItem(BaseModel):
    citation_id: str
    document_id: str
    filename: str
    page: Optional[int]
    chunk_id: Optional[int]
    content: str
    score: float
    navigation: CitationNavigation


class TableItem(BaseModel):
    citation_id: str
    document_id: str
    filename: str
    page: Optional[int]
    table_index: Optional[int]
    col_headers: Optional[str]
    description: Optional[str]
    table_json: Optional[str]
    score: float
    navigation: CitationNavigation


class NLToDocContextResponse(BaseModel):
    question: str
    workspace_id: str
    documents: List[DocumentItem]
    chunks: List[ChunkItem]
    tables: List[TableItem]
    semantic_context: Optional[SemanticContext]
    retrieval_meta: RetrievalMeta
    has_context: bool


class NLToDocAnswerResponse(BaseModel):
    question: str
    workspace_id: str
    answer: str
    documents: List[DocumentItem]
    chunks: List[ChunkItem]
    tables: List[TableItem]
    semantic_context: Optional[SemanticContext]
    retrieval_meta: RetrievalMeta
    has_context: bool
