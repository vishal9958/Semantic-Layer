import json
import uuid
from typing import List, Optional

from sqlalchemy import func as sa_func
from sqlalchemy.orm import Session

from app.db.models.document import Document, DocumentProfile, DocumentTable


# ── Document (versions) ───────────────────────────────────────────────────────

def create_document(
    db: Session,
    source_id: str,
    workspace_id: str,
    original_filename: str,
    mime_type: str,
    version: int,
    blob_path: str,
    file_size: Optional[int],
    file_hash: Optional[str],
    uploaded_by: Optional[str],
) -> Document:
    doc = Document(
        id=str(uuid.uuid4()),
        source_id=source_id,
        workspace_id=workspace_id,
        original_filename=original_filename,
        mime_type=mime_type,
        version=version,
        blob_path=blob_path,
        file_size=file_size,
        file_hash=file_hash,
        is_active=True,
        status="pending",
        uploaded_by=uploaded_by,
    )
    db.add(doc)
    db.commit()
    db.refresh(doc)
    return doc


def get_document(db: Session, workspace_id: str, doc_id: str) -> Optional[Document]:
    return (
        db.query(Document)
        .filter(Document.id == doc_id, Document.workspace_id == workspace_id)
        .first()
    )


def search_documents_by_name(
    db: Session, workspace_id: str, query: str, limit: int = 10
) -> List[Document]:
    query = (query or "").strip()
    base_filter = [
        Document.workspace_id == workspace_id,
        Document.is_active == True,
    ]
    if not query:
        return (
            db.query(Document)
            .filter(*base_filter)
            .order_by(Document.uploaded_at.desc())
            .limit(20)
            .all()
        )
    like_pattern = f"%{query}%"
    return (
        db.query(Document)
        .filter(*base_filter, Document.original_filename.ilike(like_pattern))
        .order_by(Document.uploaded_at.desc())
        .limit(limit)
        .all()
    )


def get_active_document_by_exact_name(
    db: Session, workspace_id: str, filename: str, source_id: Optional[str] = None
) -> Optional[Document]:
    query = db.query(Document).filter(
        Document.workspace_id == workspace_id,
        Document.is_active == True,
        Document.original_filename == filename,
    )
    if source_id:
        query = query.filter(Document.source_id == source_id)
    return query.first()


def get_active_document(
    db: Session, source_id: str, filename: str
) -> Optional[Document]:
    return (
        db.query(Document)
        .filter(
            Document.source_id == source_id,
            Document.original_filename == filename,
            Document.is_active == True,
        )
        .first()
    )


def get_document_by_hash(
    db: Session, source_id: str, filename: str, file_hash: str
) -> Optional[Document]:
    return (
        db.query(Document)
        .filter(
            Document.source_id == source_id,
            Document.original_filename == filename,
            Document.file_hash == file_hash,
        )
        .first()
    )


def list_versions(db: Session, source_id: str) -> List[Document]:
    return (
        db.query(Document)
        .filter(Document.source_id == source_id)
        .order_by(Document.version.desc())
        .all()
    )


def list_documents_in_source(db: Session, source_id: str) -> List[Document]:
    return (
        db.query(Document)
        .filter(Document.source_id == source_id, Document.is_active == True)
        .order_by(Document.original_filename, Document.version.desc())
        .all()
    )


def deactivate_all_versions(db: Session, source_id: str, filename: str) -> None:
    db.query(Document).filter(
        Document.source_id == source_id,
        Document.original_filename == filename,
    ).update({Document.is_active: False}, synchronize_session="fetch")
    db.commit()


def update_document_status(db: Session, doc_id: str, status: str) -> None:
    db.query(Document).filter(Document.id == doc_id).update(
        {Document.status: status}, synchronize_session="fetch"
    )
    db.commit()


def get_next_version(db: Session, source_id: str, filename: str) -> int:
    result = (
        db.query(sa_func.max(Document.version))
        .filter(
            Document.source_id == source_id,
            Document.original_filename == filename,
        )
        .scalar()
    )
    return (result or 0) + 1


# ── Topics serialization helpers ─────────────────────────────────────────────

def topics_to_json(topics: List[str]) -> str:
    return json.dumps(topics or [], ensure_ascii=False)


def topics_from_json(raw: Optional[str]) -> List[str]:
    try:
        return json.loads(raw or "[]")
    except Exception:
        return []


# ── DocumentProfile ───────────────────────────────────────────────────────────

def create_profile(db: Session, document_id: str) -> DocumentProfile:
    profile = DocumentProfile(
        id=str(uuid.uuid4()),
        document_id=document_id,
    )
    db.add(profile)
    db.commit()
    db.refresh(profile)
    return profile


def update_profile(db: Session, document_id: str, **fields) -> None:
    db.query(DocumentProfile).filter(DocumentProfile.document_id == document_id).update(
        fields, synchronize_session="fetch"
    )
    db.commit()


def get_profile(db: Session, document_id: str) -> Optional[DocumentProfile]:
    return (
        db.query(DocumentProfile)
        .filter(DocumentProfile.document_id == document_id)
        .first()
    )


# ── DocumentTable ─────────────────────────────────────────────────────────────

def create_document_table(
    db: Session,
    document_id: str,
    page: int,
    table_index: int,
    row_count: Optional[int],
    col_count: Optional[int],
    col_headers: List[str],
    description: Optional[str],
) -> DocumentTable:
    tbl = DocumentTable(
        id=str(uuid.uuid4()),
        document_id=document_id,
        page=page,
        table_index=table_index,
        row_count=row_count,
        col_count=col_count,
        col_headers_json=json.dumps(col_headers, ensure_ascii=False),
        description=description,
    )
    db.add(tbl)
    db.commit()
    db.refresh(tbl)
    return tbl


def list_document_tables(db: Session, document_id: str) -> List[DocumentTable]:
    return (
        db.query(DocumentTable)
        .filter(DocumentTable.document_id == document_id)
        .order_by(DocumentTable.page, DocumentTable.table_index)
        .all()
    )


def delete_document_tables(db: Session, document_id: str) -> None:
    db.query(DocumentTable).filter(DocumentTable.document_id == document_id).delete(
        synchronize_session="fetch"
    )
    db.commit()
