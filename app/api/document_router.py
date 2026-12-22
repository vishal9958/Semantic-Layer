import json
from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, UploadFile, status
from sqlalchemy.orm import Session

from app.api.deps import (
    get_db,
    require_user_or_mcp_token_only,
    require_workspace_editor_flex_np,
    require_workspace_unlocked,
    require_workspace_viewer_flex_np,
)
from app.domain.document import crud
from app.domain.document.crud import topics_from_json, topics_to_json
from app.domain.document.schemas import (
    DocumentProfileRead,
    DocumentRead,
    DocumentStatusRead,
    DocumentSummaryRead,
    DocumentSummaryUpdate,
    DocumentTableRead,
    DocumentVersionRead,
)
from app.domain.document.service import (
    delete_document_blobs_and_chunks,
    generate_sas_url,
    process_document,
    upload_document,
)
from app.domain.workspace import crud as workspace_crud

router = APIRouter(
    prefix="/api/workspaces/{workspace_id}/documents",
    tags=["documents"],
    # Flex auth, password-free — Bearer (frontend) OR mcp_token/API key — so
    # an external MCP service account can browse/upload documents too, not
    # just a logged-in human. No email+password fallback here: this surface
    # is meant for service-to-service callers, which should never hold a
    # real human's password (see require_user_or_mcp_token_only in deps.py).
    # Every route also declares its own min role below (viewer covers reads
    # via this router-level dependency; mutating endpoints additionally
    # require require_workspace_editor_flex_np).
    dependencies=[Depends(require_workspace_viewer_flex_np)],
)


# ── Serialisation helpers ─────────────────────────────────────────────────────

def _doc_not_found():
    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")


def _profile_read(profile) -> Optional[DocumentProfileRead]:
    if profile is None:
        return None
    return DocumentProfileRead(
        page_count=profile.page_count,
        chunk_count=profile.chunk_count,
        table_count=profile.table_count,
        processing_started_at=profile.processing_started_at.isoformat() if profile.processing_started_at else None,
        processing_completed_at=profile.processing_completed_at.isoformat() if profile.processing_completed_at else None,
        error_detail=profile.error_detail,
        summary=profile.summary,
        topics=topics_from_json(profile.topics_json),
        doc_type=profile.doc_type,
    )


def _table_read(tbl) -> DocumentTableRead:
    try:
        headers = json.loads(tbl.col_headers_json or "[]")
    except Exception:
        headers = []
    return DocumentTableRead(
        id=tbl.id,
        document_id=tbl.document_id,
        page=tbl.page,
        table_index=tbl.table_index,
        row_count=tbl.row_count,
        col_count=tbl.col_count,
        col_headers=headers,
        description=tbl.description,
        created_at=tbl.created_at.isoformat(),
    )


def _doc_read(
    doc,
    profile=None,
    tables=None,
    download_url: Optional[str] = None,
    download_url_expires_at: Optional[str] = None,
) -> DocumentRead:
    return DocumentRead(
        id=doc.id,
        source_id=doc.source_id,
        workspace_id=doc.workspace_id,
        version=doc.version,
        original_filename=doc.original_filename,
        mime_type=doc.mime_type,
        blob_path=doc.blob_path,
        file_size=doc.file_size,
        is_active=doc.is_active,
        status=doc.status,
        uploaded_by=doc.uploaded_by,
        uploaded_at=doc.uploaded_at.isoformat(),
        profile=_profile_read(profile),
        tables=[_table_read(t) for t in tables] if tables is not None else None,
        download_url=download_url,
        download_url_expires_at=download_url_expires_at,
    )


# ── Upload ────────────────────────────────────────────────────────────────────

@router.post("/{source_id}/upload", status_code=status.HTTP_202_ACCEPTED)
async def upload(
    workspace_id: str,
    source_id: str,
    background_tasks: BackgroundTasks,
    files: List[UploadFile] = File(...),
    db: Session = Depends(get_db),
    user_id: str = Depends(require_user_or_mcp_token_only),
    _role: str = Depends(require_workspace_editor_flex_np),
    _locked: None = Depends(require_workspace_unlocked),
):
    """Accepts one or more files in a single call — repeat the `files` form
    field per file (multipart/form-data), same as any multi-file upload
    input. Each file is uploaded/versioned independently, so one bad file
    doesn't block the rest; the response is a list of per-file results in
    the same order as the request."""
    source = workspace_crud.get_source(db, source_id)
    if source is None or source.workspace_id != workspace_id or source.source_type != "unstructured":
        raise HTTPException(status_code=404, detail="Source not found")

    results = []
    for file in files:
        file_bytes = await file.read()
        result = upload_document(
            db,
            workspace_id=workspace_id,
            source_id=source_id,
            file_bytes=file_bytes,
            filename=file.filename,
            mime_type=file.content_type or "application/octet-stream",
            uploaded_by=user_id,
        )
        if result["status"] != "already_indexed":
            background_tasks.add_task(process_document, db, workspace_id, result["document_id"])
            result = {**result, "message": "Processing started"}
        results.append({"filename": file.filename, **result})
    return results


# ── Versions ──────────────────────────────────────────────────────────────────

@router.get("/{source_id}/versions/{filename:path}", response_model=List[DocumentVersionRead])
def list_versions(
    workspace_id: str,
    source_id: str,
    filename: str,
    db: Session = Depends(get_db),
):
    source = workspace_crud.get_source(db, source_id)
    if source is None or source.workspace_id != workspace_id:
        raise HTTPException(status_code=404, detail="Source not found")
    all_versions = crud.list_versions(db, source_id)
    results = []
    for doc in all_versions:
        if doc.original_filename != filename:
            continue
        profile = crud.get_profile(db, doc.id)
        results.append(DocumentVersionRead(
            id=doc.id,
            version=doc.version,
            status=doc.status,
            is_active=doc.is_active,
            file_hash=doc.file_hash,
            uploaded_at=doc.uploaded_at.isoformat(),
            profile=_profile_read(profile),
        ))
    return results


# ── Document detail endpoints ─────────────────────────────────────────────────

@router.get("/{doc_id}", response_model=DocumentRead)
def get_document(
    workspace_id: str,
    doc_id: str,
    db: Session = Depends(get_db),
):
    doc = crud.get_document(db, workspace_id, doc_id)
    if doc is None:
        _doc_not_found()

    profile = crud.get_profile(db, doc_id)
    tables = crud.list_document_tables(db, doc_id)

    try:
        download_url, expires_at = generate_sas_url(doc.blob_path)
    except Exception:
        download_url, expires_at = None, None

    return _doc_read(doc, profile=profile, tables=tables,
                     download_url=download_url, download_url_expires_at=expires_at)


@router.get("/{doc_id}/status", response_model=DocumentStatusRead)
def get_document_status(
    workspace_id: str,
    doc_id: str,
    db: Session = Depends(get_db),
):
    doc = crud.get_document(db, workspace_id, doc_id)
    if doc is None:
        _doc_not_found()

    profile = crud.get_profile(db, doc_id)

    is_stalled = False
    if doc.status == "processing" and profile and profile.processing_started_at:
        elapsed = (datetime.utcnow() - profile.processing_started_at).total_seconds()
        is_stalled = elapsed > 1800

    return DocumentStatusRead(
        document_id=doc.id,
        source_id=doc.source_id,
        version=doc.version,
        status=doc.status,
        processing_started_at=profile.processing_started_at.isoformat() if profile and profile.processing_started_at else None,
        processing_completed_at=profile.processing_completed_at.isoformat() if profile and profile.processing_completed_at else None,
        page_count=profile.page_count if profile else None,
        chunk_count=profile.chunk_count if profile else None,
        table_count=profile.table_count if profile else None,
        error_detail=profile.error_detail if profile else None,
        is_stalled=is_stalled,
    )


@router.delete("/{doc_id}")
def delete_document(
    workspace_id: str,
    doc_id: str,
    db: Session = Depends(get_db),
    _role: str = Depends(require_workspace_editor_flex_np),
    _locked: None = Depends(require_workspace_unlocked),
):
    doc = crud.get_document(db, workspace_id, doc_id)
    if doc is None:
        _doc_not_found()

    was_active = doc.is_active
    source_id = doc.source_id
    filename = doc.original_filename

    delete_document_blobs_and_chunks(db, workspace_id, doc_id)

    profile = crud.get_profile(db, doc_id)
    if profile:
        db.delete(profile)
    for tbl in crud.list_document_tables(db, doc_id):
        db.delete(tbl)
    db.delete(doc)
    db.commit()

    if was_active:
        remaining = [
            d for d in crud.list_versions(db, source_id)
            if d.original_filename == filename
        ]
        if remaining:
            remaining[0].is_active = True
            db.commit()

    return {"status": "deleted", "document_id": doc_id}


@router.post("/{doc_id}/reprocess", status_code=status.HTTP_202_ACCEPTED)
def reprocess_document(
    workspace_id: str,
    doc_id: str,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    _role: str = Depends(require_workspace_editor_flex_np),
    _locked: None = Depends(require_workspace_unlocked),
):
    doc = crud.get_document(db, workspace_id, doc_id)
    if doc is None:
        _doc_not_found()

    if doc.status == "processing":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Already processing")

    delete_document_blobs_and_chunks(db, workspace_id, doc_id, delete_blob=False)

    crud.update_profile(
        db, doc_id,
        page_count=None,
        chunk_count=None,
        table_count=None,
        processing_started_at=None,
        processing_completed_at=None,
        error_detail=None,
    )
    crud.update_document_status(db, doc_id, "pending")

    background_tasks.add_task(process_document, db, workspace_id, doc_id)
    return {"status": "reprocessing", "document_id": doc_id}


@router.get("/{doc_id}/download")
def get_download_url(
    workspace_id: str,
    doc_id: str,
    db: Session = Depends(get_db),
):
    doc = crud.get_document(db, workspace_id, doc_id)
    if doc is None:
        _doc_not_found()

    download_url, expires_at = generate_sas_url(doc.blob_path)
    return {"download_url": download_url, "expires_at": expires_at}


# ── Summary management ────────────────────────────────────────────────────────

def _summary_read(doc, profile) -> DocumentSummaryRead:
    return DocumentSummaryRead(
        document_id=doc.id,
        filename=doc.original_filename,
        summary=profile.summary,
        topics=topics_from_json(profile.topics_json),
        doc_type=profile.doc_type,
        is_llm_generated=not profile.is_user_edited,
        updated_at=profile.updated_at.isoformat() if profile.updated_at else None,
    )


@router.get("/{doc_id}/summary", response_model=DocumentSummaryRead)
def get_document_summary(
    workspace_id: str,
    doc_id: str,
    db: Session = Depends(get_db),
):
    doc = crud.get_document(db, workspace_id, doc_id)
    if doc is None:
        _doc_not_found()
    profile = crud.get_profile(db, doc_id)
    if profile is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Profile not found")
    return _summary_read(doc, profile)


@router.put("/{doc_id}/summary", response_model=DocumentSummaryRead)
def update_document_summary(
    workspace_id: str,
    doc_id: str,
    body: DocumentSummaryUpdate,
    db: Session = Depends(get_db),
    _role: str = Depends(require_workspace_editor_flex_np),
    _locked: None = Depends(require_workspace_unlocked),
):
    doc = crud.get_document(db, workspace_id, doc_id)
    if doc is None:
        _doc_not_found()
    profile = crud.get_profile(db, doc_id)
    if profile is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Profile not found")

    update_dict: dict = {"is_user_edited": True}
    if body.summary is not None:
        update_dict["summary"] = body.summary
    if body.topics is not None:
        update_dict["topics_json"] = topics_to_json(body.topics)
    if body.doc_type is not None:
        update_dict["doc_type"] = body.doc_type

    crud.update_profile(db, doc_id, **update_dict)

    # Re-index to doc_profiles search (non-fatal)
    try:
        from app.search.client import azure_search_client
        from app.search.indexes import DOC_PROFILES_INDEX
        from app.domain.document.service import _embed_batch

        updated_profile = crud.get_profile(db, doc_id)
        summary_text = updated_profile.summary or ""
        summary_vector = _embed_batch([summary_text])[0] if summary_text else []

        profile_doc = {
            "id": doc_id,
            "workspace_id": workspace_id,
            "document_id": doc_id,
            "source_id": doc.source_id or "",
            "file_name": doc.original_filename,
            "doc_type": updated_profile.doc_type or "",
            "summary": summary_text,
            "topics": ", ".join(topics_from_json(updated_profile.topics_json)),
            "page_count": updated_profile.page_count,
            "chunk_count": updated_profile.chunk_count,
            "table_count": updated_profile.table_count,
            "created_at": updated_profile.created_at.isoformat() if updated_profile.created_at else "",
            "summary_vector": summary_vector,
        }
        if azure_search_client.is_configured():
            azure_search_client._search_client(DOC_PROFILES_INDEX).upload_documents(
                documents=[profile_doc]
            )
    except Exception as e:
        import logging
        logging.getLogger(__name__).warning(f"Summary re-index failed (non-fatal): {e}")

    updated_profile = crud.get_profile(db, doc_id)
    return _summary_read(doc, updated_profile)
