import hashlib
import json
import logging
import os
import tempfile
import time
import uuid
from datetime import datetime, timezone
from typing import List, Optional, Tuple

from sqlalchemy.orm import Session

from app.core.config import settings
from app.domain.document import crud
from app.domain.nl_to_doc.retrieval import _render_table_rows
from app.extractors.doc_extractor import chunk_text, extract_pages
from app.extractors.table_extractor import ExtractedTable, extract_tables_from_pages, generate_table_description
from app.search.client import azure_search_client
from app.search.indexes import DOC_CHUNKS_INDEX, DOC_TABLES_INDEX, DOC_PROFILES_INDEX

logger = logging.getLogger(__name__)

# ── Lazy Azure Blob client ────────────────────────────────────────────────────

_blob_service = None


def _get_blob_service():
    global _blob_service
    if _blob_service is None:
        from azure.storage.blob import BlobServiceClient
        _blob_service = BlobServiceClient.from_connection_string(
            settings.AZURE_BLOB_CONNECTION_STRING
        )
    return _blob_service


# ── Lazy Azure OpenAI client (for table descriptions) ────────────────────────

_aoai_client = None


def _get_aoai():
    global _aoai_client
    if _aoai_client is None:
        from openai import AzureOpenAI
        _aoai_client = AzureOpenAI(
            api_key=settings.AZURE_OPENAI_API_KEY,
            azure_endpoint=settings.AZURE_OPENAI_ENDPOINT,
            api_version=settings.AZURE_OPENAI_API_VERSION,
        )
    return _aoai_client


# ── Embedding helpers ─────────────────────────────────────────────────────────

def _embed_batch(texts: List[str]) -> List[List[float]]:
    last_err = None
    for attempt in range(1, 4):
        try:
            resp = _get_aoai().embeddings.create(
                model=settings.AZURE_OPENAI_EMBEDDING_DEPLOYMENT,
                input=texts,
            )
            return [d.embedding for d in resp.data]
        except Exception as e:
            last_err = e
            time.sleep(0.7 * attempt)
    raise RuntimeError(f"Embedding failed after 3 attempts: {last_err}")


# ── SAS URL helper ────────────────────────────────────────────────────────────

def generate_sas_url(blob_path: str, ttl_hours: int = 1) -> Tuple[str, str]:
    from datetime import timedelta
    from azure.storage.blob import generate_blob_sas, BlobSasPermissions

    svc = _get_blob_service()
    account_name = svc.account_name
    account_key = svc.credential.account_key

    expiry = datetime.now(timezone.utc) + timedelta(hours=ttl_hours)
    sas_token = generate_blob_sas(
        account_name=account_name,
        container_name=settings.AZURE_BLOB_CONTAINER,
        blob_name=blob_path,
        account_key=account_key,
        permission=BlobSasPermissions(read=True),
        expiry=expiry,
    )
    sas_url = (
        f"https://{account_name}.blob.core.windows.net"
        f"/{settings.AZURE_BLOB_CONTAINER}/{blob_path}?{sas_token}"
    )
    return sas_url, expiry.isoformat()


# ── Search delete helper (paginated) ─────────────────────────────────────────

def _delete_search_docs_by_filter(index_name: str, filter_expr: str) -> None:
    azure_search_client.delete_by_filter(index_name, filter_expr)


# ── Cleanup helper ────────────────────────────────────────────────────────────

def delete_document_blobs_and_chunks(
    db: Session, workspace_id: str, document_id: str, delete_blob: bool = True
) -> None:
    doc = crud.get_document(db, workspace_id, document_id)
    if doc and delete_blob:
        try:
            svc = _get_blob_service()
            svc.get_blob_client(
                container=settings.AZURE_BLOB_CONTAINER,
                blob=doc.blob_path,
            ).delete_blob()
        except Exception as e:
            logger.warning(f"Blob delete failed for {document_id}: {e}")

    if azure_search_client.is_configured():
        _delete_search_docs_by_filter(
            DOC_CHUNKS_INDEX, f"document_id eq '{document_id}'"
        )
        _delete_search_docs_by_filter(
            DOC_TABLES_INDEX, f"document_id eq '{document_id}'"
        )
        _delete_search_docs_by_filter(
            DOC_PROFILES_INDEX, f"document_id eq '{document_id}'"
        )

    crud.delete_document_tables(db, document_id)


# ── Upload ────────────────────────────────────────────────────────────────────

def upload_document(
    db: Session,
    workspace_id: str,
    source_id: str,
    file_bytes: bytes,
    filename: str,
    mime_type: str,
    uploaded_by: Optional[str],
) -> dict:
    file_hash = hashlib.sha256(file_bytes).hexdigest()
    file_size = len(file_bytes)

    existing = crud.get_document_by_hash(db, source_id, filename, file_hash)
    if existing and existing.status == "indexed":
        return {
            "status": "already_indexed",
            "document_id": existing.id,
            "version": existing.version,
        }
    
    version = crud.get_next_version(db, source_id, filename)

    # delete old active version from search indexes before deactivating
    if version > 1:
        old_doc = crud.get_active_document(db, source_id, filename)
        if old_doc and azure_search_client.is_configured():
            _delete_search_docs_by_filter(DOC_CHUNKS_INDEX, f"document_id eq '{old_doc.id}'")
            _delete_search_docs_by_filter(DOC_TABLES_INDEX, f"document_id eq '{old_doc.id}'")
            _delete_search_docs_by_filter(DOC_PROFILES_INDEX, f"document_id eq '{old_doc.id}'")

    crud.deactivate_all_versions(db, source_id, filename)

    blob_path = f"workspaces/{workspace_id}/sources/{source_id}/v{version}/{filename}"

    svc = _get_blob_service()
    blob_client = svc.get_blob_client(
        container=settings.AZURE_BLOB_CONTAINER,
        blob=blob_path,
    )
    blob_client.upload_blob(file_bytes, overwrite=True)

    doc = crud.create_document(
        db,
        source_id=source_id,
        workspace_id=workspace_id,
        original_filename=filename,
        mime_type=mime_type,
        version=version,
        blob_path=blob_path,
        file_size=file_size,
        file_hash=file_hash,
        uploaded_by=uploaded_by,
    )

    crud.create_profile(db, doc.id)

    return {
        "status": "queued",
        "document_id": doc.id,
        "source_id": source_id,
        "version": version,
    }


# ── Process ───────────────────────────────────────────────────────────────────

def process_document(db: Session, workspace_id: str, document_id: str) -> None:
    tmp_path: Optional[str] = None
    try:
        crud.update_document_status(db, document_id, "processing")
        crud.update_profile(db, document_id, processing_started_at=datetime.utcnow())

        doc = crud.get_document(db, workspace_id, document_id)
        if doc is None:
            raise RuntimeError(f"Document {document_id} not found")

        filename = doc.original_filename
        mime_type = doc.mime_type

        # download blob to tempfile (streamed)
        svc = _get_blob_service()
        blob_client = svc.get_blob_client(
            container=settings.AZURE_BLOB_CONTAINER,
            blob=doc.blob_path,
        )
        ext = os.path.splitext(filename)[-1] or ".bin"
        fd, tmp_path = tempfile.mkstemp(suffix=ext)
        os.close(fd)
        with open(tmp_path, "wb") as f:
            stream = blob_client.download_blob()
            for chunk in stream.chunks():
                f.write(chunk)

        # extract pages
        pages, extract_err = extract_pages(tmp_path, mime_type, filename)
        if extract_err:
            logger.warning(
                f"[process_document] extract_pages returned non-fatal error for "
                f"doc_id={document_id} file='{filename}': {extract_err}"
            )
        if not pages:
            logger.error(
                f"[process_document] No pages extracted for doc_id={document_id} "
                f"file='{filename}' mime={mime_type} extract_err='{extract_err}'"
            )
            crud.update_document_status(db, document_id, "failed")
            crud.update_profile(
                db, document_id,
                error_detail=extract_err or "No pages extracted",
                processing_completed_at=datetime.utcnow(),
            )
            return
        logger.info(
            f"[process_document] Extracted {len(pages)} pages from '{filename}' "
            f"(doc_id={document_id})"
        )

        # split tables out of page text
        clean_pages, extracted_tables = extract_tables_from_pages(pages)

        now_iso = datetime.utcnow().isoformat()

        # ── Text chunks ───────────────────────────────────────────────────────
        chunk_docs: List[dict] = []
        embed_inputs: List[str] = []

        for page_num, page_text in clean_pages:
            if not (page_text or "").strip():
                continue
            chunks = chunk_text(page_text)
            for ci, ch in enumerate(chunks, start=1):
                chunk_docs.append({
                    "id": str(uuid.uuid4()),
                    "workspace_id": workspace_id,
                    "document_id": document_id,
                    "source_id": doc.source_id or "",
                    "file_name": filename,
                    "page": page_num,
                    "chunk_id": ci,
                    "content": ch,
                    "created_at": now_iso,
                })
                embed_inputs.append(ch)

        # embed in batches of 64
        vectors: List[List[float]] = []
        for i in range(0, len(embed_inputs), 64):
            vectors.extend(_embed_batch(embed_inputs[i:i + 64]))

        for doc_entry, vec in zip(chunk_docs, vectors):
            doc_entry["content_vector"] = vec

        # upload to search in batches of 500
        if azure_search_client.is_configured() and chunk_docs:
            sc = azure_search_client._search_client(DOC_CHUNKS_INDEX)
            for i in range(0, len(chunk_docs), 500):
                sc.upload_documents(documents=chunk_docs[i:i + 500])

        # ── Tables ───────────────────────────────────────────────────────────
        table_search_docs: List[dict] = []

        for table in extracted_tables:
            description = _llm_table_description(table, filename)
            if not description:
                description = generate_table_description(table)

            crud.create_document_table(
                db,
                document_id=document_id,
                page=table.page,
                table_index=table.table_index,
                row_count=table.row_count,
                col_count=table.col_count,
                col_headers=table.col_headers,
                description=description,
            )

            try:
                rendered_rows = _render_table_rows(table.raw_json)
                embed_text = f"{description}\n\n{rendered_rows}" if rendered_rows else description
                desc_vector = _embed_batch([embed_text])[0]
            except Exception:
                desc_vector = []

            table_search_docs.append({
                "id": str(uuid.uuid4()),
                "workspace_id": workspace_id,
                "document_id": document_id,
                "source_id": doc.source_id or "",
                "file_name": filename,
                "page": table.page,
                "table_index": table.table_index,
                "col_headers": ", ".join(table.col_headers),
                "description": description,
                "table_json": table.raw_json,
                "created_at": now_iso,
                "description_vector": desc_vector,
            })

        if azure_search_client.is_configured() and table_search_docs:
            sc = azure_search_client._search_client(DOC_TABLES_INDEX)
            for i in range(0, len(table_search_docs), 500):
                sc.upload_documents(documents=table_search_docs[i:i + 500])

        # ── Finalize ──────────────────────────────────────────────────────────
        page_count = len(clean_pages)
        chunk_count = len(chunk_docs)
        table_count = len(extracted_tables)

        crud.update_profile(
            db,
            document_id,
            page_count=page_count,
            chunk_count=chunk_count,
            table_count=table_count,
            processing_completed_at=datetime.utcnow(),
        )

        # ── Generate and index document search profile (non-fatal) ────────────
        try:
            sample_chunks = [c["content"] for c in chunk_docs]
            table_descs = [t["description"] for t in table_search_docs if t.get("description")]
            profile_data = _generate_document_summary(filename, sample_chunks, table_descs)

            existing_profile = crud.get_profile(db, document_id)
            if existing_profile and existing_profile.is_user_edited:
                summary_for_index = existing_profile.summary or profile_data["summary"]
                topics_for_index = crud.topics_from_json(existing_profile.topics_json) or profile_data["topics"]
                doc_type_for_index = existing_profile.doc_type or profile_data["doc_type"]
            else:
                crud.update_profile(
                    db, document_id,
                    summary=profile_data["summary"],
                    topics_json=crud.topics_to_json(profile_data["topics"]),
                    doc_type=profile_data["doc_type"],
                    is_user_edited=False,
                )
                summary_for_index = profile_data["summary"]
                topics_for_index = profile_data["topics"]
                doc_type_for_index = profile_data["doc_type"]

            profile_doc = {
                "id": document_id,
                "workspace_id": workspace_id,
                "document_id": document_id,
                "source_id": doc.source_id or "",
                "file_name": filename,
                "doc_type": doc_type_for_index,
                "summary": summary_for_index,
                "topics": ", ".join(topics_for_index),
                "page_count": page_count,
                "chunk_count": chunk_count,
                "table_count": table_count,
                "created_at": datetime.utcnow().isoformat(),
            }
            profile_doc["summary_vector"] = _embed_batch([summary_for_index])[0]
            if azure_search_client.is_configured():
                azure_search_client._search_client(DOC_PROFILES_INDEX).upload_documents(
                    documents=[profile_doc]
                )
        except Exception as e:
            logger.warning(f"Doc profile indexing failed (non-fatal): {e}")

        crud.update_document_status(db, document_id, "indexed")

    except Exception as e:
        logger.exception(f"process_document failed for {document_id}: {e}")
        try:
            crud.update_document_status(db, document_id, "failed")
            crud.update_profile(
                db, document_id,
                error_detail=str(e),
                processing_completed_at=datetime.utcnow(),
            )
        except Exception:
            pass
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except Exception:
                pass


def _generate_document_summary(
    filename: str,
    all_chunks: List[str],
    table_descriptions: List[str],
) -> dict:
    """
    Rolling summarization across all chunks.
    Pass 1..N: summarize chunk batches of 10, carrying forward summary + raw topic signals.
    Final pass: condense rolling summary + merge/deduplicate all topic signals.
    Falls back gracefully if LLM fails on any pass.
    """
    BATCH_SIZE = 10
    fallback = {"summary": filename, "topics": [], "doc_type": "other"}
    if not all_chunks:
        return fallback
    try:
        llm = _get_aoai()
    except Exception:
        return fallback

    batches = [all_chunks[i:i + BATCH_SIZE] for i in range(0, len(all_chunks), BATCH_SIZE)]

    # Distribute table descriptions proportionally across batches
    tables_per_batch: List[List[str]] = [[] for _ in batches]
    if table_descriptions:
        for idx, td in enumerate(table_descriptions):
            batch_idx = min(idx * len(batches) // len(table_descriptions), len(batches) - 1)
            tables_per_batch[batch_idx].append(td)

    prev_summary = ""
    all_raw_topics: List[str] = []
    doc_type = "other"
    single_pass = len(batches) == 1

    for batch_idx, batch in enumerate(batches):
        batch_text = "\n\n".join(batch)
        batch_tables = "\n".join(tables_per_batch[batch_idx]) or "None"

        if single_pass:
            prompt = (
                f"You are analyzing a document called '{filename}'.\n"
                f"Content:\n{batch_text}\n"
                f"Table data:\n{batch_tables}\n"
                "Return a JSON object with exactly these keys:\n"
                "- summary: comprehensive summary of the entire document (8-15 sentences)\n"
                "- topics: list of 5-10 most important topic keywords that best represent this document\n"
                "- doc_type: one of [financial_report, policy_document, technical_spec, "
                "contract, presentation, research_paper, manual, other]"
            )
        else:
            prompt = (
                f"You are summarizing part {batch_idx + 1} of {len(batches)} of a document called '{filename}'.\n"
                f"Previous summary so far:\n{prev_summary or 'None — this is the first section.'}\n"
                f"New content to incorporate:\n{batch_text}\n"
                f"Table data in this section:\n{batch_tables}\n"
                "Return a JSON object with exactly these keys:\n"
                "- summary: updated running summary incorporating previous + new content "
                "(max 8 sentences, keep it concise as more content is coming)\n"
                "- topics: list of 3-5 topic keywords found in THIS section only "
                "(raw signals, duplicates across sections are fine)\n"
                "- doc_type: one of [financial_report, policy_document, technical_spec, "
                "contract, presentation, research_paper, manual, other]"
            )

        try:
            resp = llm.chat.completions.create(
                model=settings.AZURE_OPENAI_DEPLOYMENT,
                messages=[{"role": "user", "content": prompt}],
                response_format={"type": "json_object"},
                temperature=0.2,
                max_tokens=1000,
            )
            data = json.loads(resp.choices[0].message.content)
            prev_summary = data.get("summary", prev_summary)
            batch_topics = data.get("topics", [])
            if isinstance(batch_topics, list):
                all_raw_topics.extend(batch_topics)
            doc_type = data.get("doc_type", doc_type)
        except Exception as e:
            logger.warning(f"Summary pass {batch_idx + 1}/{len(batches)} failed (carrying forward): {e}")
            continue

    if not prev_summary:
        return fallback

    # Single pass already produced final output — skip condensation
    if single_pass:
        return {"summary": prev_summary, "topics": all_raw_topics[:10], "doc_type": doc_type}

    # Final condensation pass — polish summary + merge/deduplicate topics
    all_tables_text = "\n".join(table_descriptions) or "None"
    raw_topics_text = ", ".join(all_raw_topics)
    condensation_prompt = (
        f"You have finished reading all {len(batches)} sections of a document called '{filename}'.\n"
        f"Full running summary built across all sections:\n{prev_summary}\n"
        f"Raw topic signals collected across all sections (may contain duplicates and overlaps):\n{raw_topics_text}\n"
        f"All table descriptions from the document:\n{all_tables_text}\n"
        "Produce the final document profile as a JSON object with exactly these keys:\n"
        "- summary: final polished and comprehensive summary of the entire document (8-15 sentences). "
        "Incorporate any important details from the table descriptions that were missed in the running summary.\n"
        "- topics: merge semantically similar raw topic signals (e.g. 'employee leave' + 'annual leave' → "
        "'leave policy'), remove redundant ones, return 5-10 final topics that best represent the entire document\n"
        "- doc_type: final classification — one of [financial_report, policy_document, technical_spec, "
        "contract, presentation, research_paper, manual, other]"
    )
    try:
        resp = llm.chat.completions.create(
            model=settings.AZURE_OPENAI_DEPLOYMENT,
            messages=[{"role": "user", "content": condensation_prompt}],
            response_format={"type": "json_object"},
            temperature=0.2,
            max_tokens=1500,
        )
        final = json.loads(resp.choices[0].message.content)
        return {
            "summary": final.get("summary", prev_summary),
            "topics": final.get("topics", all_raw_topics[:10]),
            "doc_type": final.get("doc_type", doc_type),
        }
    except Exception as e:
        logger.warning(f"Final condensation pass failed, using rolling summary: {e}")
        return {
            "summary": prev_summary,
            "topics": list(dict.fromkeys(all_raw_topics))[:10],
            "doc_type": doc_type,
        }


def _llm_table_description(table: ExtractedTable, filename: str) -> Optional[str]:
    try:
        headers = ", ".join(table.col_headers) if table.col_headers else "none"
        first_data_row = ""
        if len(table.grid) > 1:
            first_data_row = ", ".join(str(c) for c in table.grid[1])
        prompt = (
            f"Summarize this table in one sentence for search retrieval. "
            f"Headers: {headers}. "
            f"First row sample: {first_data_row}. "
            f"Page {table.page} of document {filename}."
        )
        resp = _get_aoai().chat.completions.create(
            model=settings.AZURE_OPENAI_DEPLOYMENT,
            messages=[{"role": "user", "content": prompt}],
            max_tokens=120,
            temperature=0,
        )
        return resp.choices[0].message.content.strip()
    except Exception as e:
        logger.warning(f"LLM table description failed: {e}")
        return None
