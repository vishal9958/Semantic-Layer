from typing import List, Optional

from pydantic import BaseModel


class DocumentTableRead(BaseModel):
    id: str
    document_id: str
    page: int
    table_index: int
    row_count: Optional[int]
    col_count: Optional[int]
    col_headers: List[str]
    description: Optional[str]
    created_at: str


class DocumentProfileRead(BaseModel):
    page_count: Optional[int]
    chunk_count: Optional[int]
    table_count: Optional[int]
    processing_started_at: Optional[str]
    processing_completed_at: Optional[str]
    error_detail: Optional[str]
    summary: Optional[str]
    topics: List[str]
    doc_type: Optional[str]


class DocumentRead(BaseModel):
    id: str
    source_id: str
    workspace_id: str
    version: int
    original_filename: str
    mime_type: str
    blob_path: str
    file_size: Optional[int]
    is_active: bool
    status: str
    uploaded_by: Optional[str]
    uploaded_at: str
    profile: Optional[DocumentProfileRead]
    tables: Optional[List[DocumentTableRead]]
    download_url: Optional[str]
    download_url_expires_at: Optional[str]


class DocumentStatusRead(BaseModel):
    document_id: str
    source_id: str
    version: int
    status: str
    processing_started_at: Optional[str]
    processing_completed_at: Optional[str]
    page_count: Optional[int]
    chunk_count: Optional[int]
    table_count: Optional[int]
    error_detail: Optional[str]
    is_stalled: bool


class DocumentVersionRead(BaseModel):
    id: str
    version: int
    status: str
    is_active: bool
    file_hash: Optional[str]
    uploaded_at: str
    profile: Optional[DocumentProfileRead]


class DocumentSummaryUpdate(BaseModel):
    summary: Optional[str] = None
    topics: Optional[List[str]] = None
    doc_type: Optional[str] = None


class DocumentSummaryRead(BaseModel):
    document_id: str
    filename: str
    summary: Optional[str]
    topics: List[str]
    doc_type: Optional[str]
    is_llm_generated: bool
    updated_at: Optional[str]
