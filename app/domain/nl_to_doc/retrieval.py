import json
import re
import logging
from typing import List, Optional

from app.core.config import settings

logger = logging.getLogger(__name__)

# ── Embedding ─────────────────────────────────────────────────────────────────

_aoai_client = None


def _get_aoai_client():
    global _aoai_client
    if _aoai_client is None:
        from openai import AzureOpenAI
        _aoai_client = AzureOpenAI(
            azure_endpoint=settings.AZURE_OPENAI_ENDPOINT,
            api_key=settings.AZURE_OPENAI_API_KEY,
            api_version=settings.AZURE_OPENAI_API_VERSION,
        )
    return _aoai_client


def _embed_question(question: str) -> List[float]:
    client = _get_aoai_client()
    resp = client.embeddings.create(
        model=settings.AZURE_OPENAI_EMBEDDING_DEPLOYMENT,
        input=[question[:8000]],
    )
    return resp.data[0].embedding


# ── Topic overlap scorer ──────────────────────────────────────────────────────

STOPWORDS = {
    "a", "an", "the", "is", "it", "in", "on", "at", "to", "for",
    "of", "and", "or", "what", "how", "when", "where", "which",
    "was", "were", "are", "be", "been", "being", "have", "has",
    "had", "do", "does", "did", "will", "would", "could", "should",
    "me", "my", "we", "our", "you", "your", "they", "their",
    "this", "that", "with", "from", "by", "about", "can", "i",
}


def _topic_overlap_score(question: str, topics_csv: str) -> float:
    if not topics_csv:
        return 0.0
    topics = [t.strip().lower() for t in topics_csv.split(",") if t.strip()]
    if not topics:
        return 0.0
    words = re.findall(r"[a-z0-9]+", question.lower())
    keywords = [w for w in words if w not in STOPWORDS and len(w) > 2]
    if not keywords:
        return 0.0
    bigrams = [f"{keywords[i]} {keywords[i+1]}" for i in range(len(keywords) - 1)]
    all_terms = keywords + bigrams
    matches = 0
    for term in all_terms:
        for topic in topics:
            if term in topic or topic in term:
                matches += 1
                break
    return min(matches / len(all_terms), 1.0)


# ── Gap-based selector ────────────────────────────────────────────────────────

def _gap_based_select(
    candidates: List[dict],
    max_docs: int = 3,
    gap_threshold: float = 0.15,
) -> List[dict]:
    if not candidates:
        return []
    selected = [candidates[0]]
    for i in range(1, min(max_docs, len(candidates))):
        gap = candidates[i - 1]["combined_score"] - candidates[i]["combined_score"]
        if gap < gap_threshold:
            selected.append(candidates[i])
        else:
            break
    return selected


# ── Public API ────────────────────────────────────────────────────────────────

def select_documents(
    db,
    workspace_id: str,
    question: str,
    top_candidates: int = 5,
    topic_weight: float = 0.15,
    max_docs: int = 3,
    gap_threshold: float = 0.10,
    source_id: Optional[str] = None,
) -> List[dict]:
    """
    Step 1 of NL-to-Doc pipeline.
    Returns list of selected document dicts (max 3), sorted by combined_score desc.
    Each dict contains: document_id, source_id, filename, doc_type, summary,
                        topics_csv, vector_score, topic_score, combined_score.
    Returns empty list if no documents found or search unavailable.

    `source_id`, when given, restricts candidates to that one source (a
    caller-provided pointer to which document collection to answer from,
    rather than letting the selector search the whole workspace).
    """
    logger.info(
        f"[select_documents] workspace={workspace_id} source_id={source_id} "
        f"question='{question[:80]}...'"
    )

    try:
        question_vector = _embed_question(question)
    except Exception as e:
        logger.error(f"[select_documents] Embedding failed: {e}")
        return []

    try:
        from azure.search.documents.models import VectorizedQuery
        from app.search.indexes import DOC_PROFILES_INDEX
        from app.search.client import azure_search_client

        search_client = azure_search_client._search_client(DOC_PROFILES_INDEX)
        vector_query = VectorizedQuery(
            vector=question_vector,
            k_nearest_neighbors=top_candidates,
            fields="summary_vector",
        )
        search_filter = f"workspace_id eq '{workspace_id}'"
        if source_id:
            search_filter += f" and source_id eq '{source_id}'"
        results = search_client.search(
            search_text=None,
            vector_queries=[vector_query],
            filter=search_filter,
            select=[
                "document_id", "source_id", "file_name",
                "doc_type", "summary", "topics", "table_count",
            ],
            top=top_candidates,
        )
        raw_results = list(results)
    except Exception as e:
        logger.error(f"[select_documents] Azure Search failed: {e}")
        return []

    if not raw_results:
        logger.info(f"[select_documents] No documents found in index for workspace={workspace_id}")
        return []

    candidates = []
    for r in raw_results:
        vector_score = r.get("@search.score", 0.0)
        topics_csv = r.get("topics", "") or ""
        topic_score = _topic_overlap_score(question, topics_csv)
        combined = round(vector_score + (topic_weight * topic_score), 4)
        candidates.append({
            "document_id": r.get("document_id"),
            "source_id": r.get("source_id"),
            "filename": r.get("file_name"),
            "doc_type": r.get("doc_type"),
            "summary": r.get("summary"),
            "topics_csv": topics_csv,
            "vector_score": round(vector_score, 4),
            "topic_score": round(topic_score, 4),
            "table_count": r.get("table_count", 0),
            "combined_score": combined,
        })
        logger.info(
            f"[select_documents] candidate='{r.get('file_name')}' "
            f"vector={vector_score:.4f} topic_boost={round(topic_weight * topic_score, 4):.4f} combined={combined:.4f}"
        )

    candidates.sort(key=lambda x: x["combined_score"], reverse=True)

    selected = _gap_based_select(candidates, max_docs=max_docs, gap_threshold=gap_threshold)
    logger.info(
        f"[select_documents] Selected {len(selected)}/{len(candidates)} docs: "
        f"{[d['filename'] for d in selected]}"
    )
    return selected


# ── Table rendering ───────────────────────────────────────────────────────────

def _render_table_rows(table_json_str: str) -> str:
    """Parse table_json and render as pipe-separated markdown table."""
    try:
        data = json.loads(table_json_str or "{}")
        rows = data.get("rows", [])
        if not rows:
            return ""
        lines = []
        for i, row in enumerate(rows):
            lines.append(" | ".join(str(cell) for cell in row))
            if i == 0:
                lines.append(" | ".join(["---"] * len(row)))
        return "\n".join(lines)
    except Exception:
        return ""


def _navigation_for(mime_type: str, page: int) -> dict:
    mime = (mime_type or "").lower()
    if "pdf" in mime or "presentationml" in mime:
        return {"type": "page", "anchor": f"#page={page}"}
    return {"type": "search", "anchor": None}


# ── Chunk and table retrieval ─────────────────────────────────────────────────

def retrieve_chunks_and_tables(
    workspace_id: str,
    question: str,
    selected_docs: List[dict],
    chunks_per_doc: int = 5,
    tables_per_doc: int = 2,
    max_chunks_total: int = 10,
    max_tables_total: int = 5,
) -> dict:
    if not selected_docs:
        return {"chunks": [], "tables": []}

    doc_ids = [d["document_id"] for d in selected_docs]
    filter_expr = " or ".join([f"document_id eq '{did}'" for did in doc_ids])

    try:
        question_vector = _embed_question(question)
    except Exception as e:
        logger.error(f"[retrieve_chunks_and_tables] Embedding failed: {e}")
        return {"chunks": [], "tables": []}

    # ── Chunks ────────────────────────────────────────────────────────────────
    all_chunks: List[dict] = []
    try:
        from azure.search.documents.models import VectorizedQuery
        from app.search.indexes import DOC_CHUNKS_INDEX
        from app.search.client import azure_search_client

        chunk_query = VectorizedQuery(
            vector=question_vector,
            k_nearest_neighbors=chunks_per_doc * len(selected_docs),
            fields="content_vector",
        )
        chunk_results = azure_search_client._search_client(DOC_CHUNKS_INDEX).search(
            search_text=None,
            vector_queries=[chunk_query],
            filter=filter_expr,
            select=["document_id", "source_id", "file_name", "page", "chunk_id", "content"],
            top=chunks_per_doc * len(selected_docs),
        )
        for r in chunk_results:
            all_chunks.append({
                "document_id": r.get("document_id"),
                "source_id": r.get("source_id"),
                "filename": r.get("file_name"),
                "page": r.get("page"),
                "chunk_id": r.get("chunk_id"),
                "content": r.get("content"),
                "score": round(r.get("@search.score", 0.0), 4),
                "type": "chunk",
            })
    except Exception as e:
        logger.error(f"[retrieve_chunks_and_tables] Chunk search failed: {e}")

    # ── Tables ────────────────────────────────────────────────────────────────
    all_tables: List[dict] = []
    has_tables = sum(d.get("table_count", 0) for d in selected_docs) > 0
    if has_tables:
        try:
            from azure.search.documents.models import VectorizedQuery
            from app.search.indexes import DOC_TABLES_INDEX
            from app.search.client import azure_search_client

            table_query = VectorizedQuery(
                vector=question_vector,
                k_nearest_neighbors=tables_per_doc * len(selected_docs),
                fields="description_vector",
            )
            table_results = azure_search_client._search_client(DOC_TABLES_INDEX).search(
                search_text=None,
                vector_queries=[table_query],
                filter=filter_expr,
                select=[
                    "document_id", "source_id", "file_name", "page",
                    "table_index", "col_headers", "description", "table_json",
                ],
                top=tables_per_doc * len(selected_docs),
            )
            for r in table_results:
                all_tables.append({
                    "document_id": r.get("document_id"),
                    "source_id": r.get("source_id"),
                    "filename": r.get("file_name"),
                    "page": r.get("page"),
                    "table_index": r.get("table_index"),
                    "col_headers": r.get("col_headers"),
                    "description": r.get("description"),
                    "table_json": r.get("table_json"),
                    "score": round(r.get("@search.score", 0.0), 4),
                    "type": "table",
                })
        except Exception as e:
            logger.error(f"[retrieve_chunks_and_tables] Table search failed: {e}")

    chunks = sorted(all_chunks, key=lambda x: x["score"], reverse=True)[:max_chunks_total]
    tables = sorted(all_tables, key=lambda x: x["score"], reverse=True)[:max_tables_total]

    logger.info(
        f"[retrieve_chunks_and_tables] workspace={workspace_id} "
        f"selected_docs={[d['filename'] for d in selected_docs]} "
        f"chunks_retrieved={len(chunks)} tables_retrieved={len(tables)}"
    )
    return {"chunks": chunks, "tables": tables}


# ── Context builder ───────────────────────────────────────────────────────────

def build_doc_context(
    workspace_id: str,
    question: str,
    selected_docs: List[dict],
    chunks: List[dict],
    tables: List[dict],
    mime_types: dict,
) -> dict:
    documents = []
    for d in selected_docs:
        topics_csv = d.get("topics_csv") or ""
        topics = [t.strip() for t in topics_csv.split(",") if t.strip()]
        documents.append({
            "document_id": d["document_id"],
            "filename": d["filename"],
            "source_id": d.get("source_id"),
            "combined_score": d["combined_score"],
            "doc_type": d.get("doc_type"),
            "topics": topics,
            "summary": d.get("summary") or "",
        })

    chunks_out = []
    counter = 1
    for c in sorted(chunks, key=lambda x: x["score"], reverse=True):
        citation_id = f"C{counter}"
        counter += 1
        document_id = c.get("document_id")
        chunks_out.append({
            "citation_id": citation_id,
            "document_id": document_id,
            "filename": c.get("filename", ""),
            "page": c.get("page"),
            "chunk_id": c.get("chunk_id"),
            "content": c.get("content", ""),
            "score": c.get("score", 0.0),
            "navigation": _navigation_for(mime_types.get(document_id, ""), c.get("page")),
        })

    tables_out = []
    for t in sorted(tables, key=lambda x: x["score"], reverse=True):
        citation_id = f"C{counter}"
        counter += 1
        document_id = t.get("document_id")
        tables_out.append({
            "citation_id": citation_id,
            "document_id": document_id,
            "filename": t.get("filename", ""),
            "page": t.get("page"),
            "table_index": t.get("table_index"),
            "col_headers": t.get("col_headers", ""),
            "description": t.get("description", ""),
            "table_json": t.get("table_json", ""),
            "score": t.get("score", 0.0),
            "navigation": _navigation_for(mime_types.get(document_id, ""), t.get("page")),
        })

    return {
        "documents": documents,
        "chunks": chunks_out,
        "tables": tables_out,
    }
