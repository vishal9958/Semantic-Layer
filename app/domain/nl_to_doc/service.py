import logging
from typing import Optional

from app.domain.nl_to_doc.generator import generate_answer
from app.domain.nl_to_doc.retrieval import (
    select_documents,
    retrieve_chunks_and_tables,
    build_doc_context,
)

logger = logging.getLogger(__name__)

_EMPTY_SEMANTIC = {"kpis": [], "rules": [], "tribal": []}


def _fetch_unstructured_semantic_context(db, workspace_id: str) -> dict:
    from app.db.models.ontology import OntologyTermModel, BusinessRuleModel, TribalKnowledgeModel

    kpis_raw = (
        db.query(OntologyTermModel)
        .filter(
            OntologyTermModel.workspace_id == workspace_id,
            OntologyTermModel.is_active == True,
            OntologyTermModel.data_scope.in_(["unstructured", "both"]),
        )
        .all()
    )
    rules_raw = (
        db.query(BusinessRuleModel)
        .filter(
            BusinessRuleModel.workspace_id == workspace_id,
            BusinessRuleModel.is_active == True,
            BusinessRuleModel.data_scope.in_(["unstructured", "both"]),
        )
        .all()
    )
    tribal_raw = (
        db.query(TribalKnowledgeModel)
        .filter(
            TribalKnowledgeModel.workspace_id == workspace_id,
            TribalKnowledgeModel.is_active == True,
            TribalKnowledgeModel.data_scope.in_(["unstructured", "both"]),
        )
        .all()
    )

    # Structured JSON for API response
    kpis = [
        {"id": k.id, "term": k.term, "category": k.category, "definition": k.definition,
         "formula": k.formula, "condition": k.condition}
        for k in kpis_raw
    ]
    rules = [
        {"id": r.id, "rule": r.rule, "rule_type": r.rule_type}
        for r in rules_raw
    ]
    tribal = [
        {"id": t.id, "title": t.title, "content": t.content, "scope": t.scope}
        for t in tribal_raw
    ]

    # Context string for LLM injection
    sections = []
    if kpis_raw:
        lines = ["=== KPIs & Definitions ==="]
        for k in kpis_raw:
            line = f"- {k.term} ({k.category}): {k.definition}"
            if k.formula:
                line += f" | Formula: {k.formula}"
            if k.condition:
                line += f" | Condition: {k.condition}"
            lines.append(line)
        sections.append("\n".join(lines))
    if rules_raw:
        lines = ["=== Business Rules ==="]
        for r in rules_raw:
            lines.append(f"- [{r.rule_type.upper()}] {r.rule}")
        sections.append("\n".join(lines))
    if tribal_raw:
        lines = ["=== Tribal Knowledge ==="]
        for t in tribal_raw:
            lines.append(f"- {t.title}: {t.content}")
        sections.append("\n".join(lines))

    return {
        "context_str": "\n\n".join(sections),
        "structured": {"kpis": kpis, "rules": rules, "tribal": tribal},
    }


def _build_llm_context_string(documents: list, chunks: list, tables: list, semantic_ctx_str: str) -> str:
    from app.domain.nl_to_doc.retrieval import _render_table_rows
    parts = []
    if semantic_ctx_str:
        parts.append(semantic_ctx_str)
    if documents:
        lines = ["=== Document Summaries ==="]
        for d in documents:
            if d.get("summary"):
                lines.append(f"[DOC_SUMMARY: {d['filename']}]")
                lines.append(d["summary"])
                lines.append("")
        parts.append("\n".join(lines))
    passage_lines = []
    for c in chunks:
        passage_lines.append(
            f"[{c['citation_id']}][Source: {c['filename']} | Page {c['page']} | Chunk {c['chunk_id']}]\n{c['content']}"
        )
    for t in tables:
        rendered = _render_table_rows(t.get("table_json", ""))
        passage_lines.append(
            f"[{t['citation_id']}][Table: {t['filename']} | Page {t['page']} | Table {t['table_index']}]\n"
            f"Columns: {t.get('col_headers', '')}\n{rendered}"
        )
    if passage_lines:
        parts.append("=== Retrieved Passages ===\n" + "\n\n".join(passage_lines))
    return "\n\n".join(parts)


def build_doc_context_for_question(
    db,
    workspace_id: str,
    question: str,
    chunks_per_doc: int = 5,
    tables_per_doc: int = 2,
    max_chunks_total: int = 10,
    max_tables_total: int = 5,
    document_name: Optional[str] = None,
    source_id: Optional[str] = None,
) -> dict:
    """
    `source_id`, when given, points retrieval at just that source's documents
    — with document_name it also scopes the exact-name lookup to that source;
    without it, it's passed to the document selector (select_documents) so
    only that source's documents are candidates.
    """
    from app.domain.document import crud as doc_crud
    # Step 1 — document selection
    if document_name:
        exact_doc = doc_crud.get_active_document_by_exact_name(db, workspace_id, document_name, source_id=source_id)
        if exact_doc:
            profile = doc_crud.get_profile(db, exact_doc.id)
            topics_list = doc_crud.topics_from_json(profile.topics_json if profile else None)
            selected_docs = [{
                "document_id": exact_doc.id,
                "filename": exact_doc.original_filename,
                "source_id": exact_doc.source_id,
                "combined_score": 1.0,
                "table_count": profile.table_count if profile else 0,
                "doc_type": profile.doc_type if profile else None,
                "summary": profile.summary if profile else "",
                "topics_csv": ", ".join(topics_list),
            }]
            logger.info(
                f"[build_doc_context_for_question] Exact document_name match '{document_name}' "
                f"— skipping document selector"
            )
        else:
            logger.info(
                f"[build_doc_context_for_question] document_name='{document_name}' provided but "
                f"no exact active match found; falling back to document selector"
            )
            selected_docs = select_documents(db, workspace_id, question, source_id=source_id)
    else:
        selected_docs = select_documents(db, workspace_id, question, source_id=source_id)

    if not selected_docs:
        logger.info(f"[build_doc_context_for_question] No documents selected for workspace={workspace_id}")
        return {
            "question": question,
            "workspace_id": workspace_id,
            "documents": [],
            "chunks": [],
            "tables": [],
            "semantic_context": {"kpis": [], "rules": [], "tribal": []},
            "retrieval_meta": {
                "docs_selected": 0,
                "chunks_retrieved": 0,
                "tables_retrieved": 0,
                "doc_selection_scores": {},
            },
            "has_context": False,
        }

    # Step 2 — fetch mime_types from DB for navigation type resolution
    mime_types = {}
    for doc in selected_docs:
        doc_row = doc_crud.get_document(db, workspace_id, doc["document_id"])
        if doc_row:
            mime_types[doc["document_id"]] = doc_row.mime_type

    # Step 3 — chunk and table retrieval
    retrieval = retrieve_chunks_and_tables(
        workspace_id=workspace_id,
        question=question,
        selected_docs=selected_docs,
        chunks_per_doc=chunks_per_doc,
        tables_per_doc=tables_per_doc,
        max_chunks_total=max_chunks_total,
        max_tables_total=max_tables_total,
    )
    chunks = retrieval["chunks"]
    tables = retrieval["tables"]

    # Step 4 — build structured context (documents, chunks, tables)
    context_result = build_doc_context(
        workspace_id=workspace_id,
        question=question,
        selected_docs=selected_docs,
        chunks=chunks,
        tables=tables,
        mime_types=mime_types,
    )

    # Step 4b — fetch unstructured-scoped semantic context (KPIs/rules/tribal) as structured JSON
    semantic_result = _fetch_unstructured_semantic_context(db, workspace_id)
    semantic_context = semantic_result["structured"]

    # Step 5 — assemble retrieval metadata
    retrieval_meta = {
        "docs_selected": len(selected_docs),
        "chunks_retrieved": len(chunks),
        "tables_retrieved": len(tables),
        "doc_selection_scores": {
            d["filename"]: d["combined_score"] for d in selected_docs
        },
    }

    has_context = bool(context_result["documents"])
    logger.info(
        f"[build_doc_context_for_question] workspace={workspace_id} "
        f"docs_selected={len(selected_docs)} "
        f"chunks={len(chunks)} tables={len(tables)} "
        f"has_context={has_context}"
    )

    return {
        "question": question,
        "workspace_id": workspace_id,
        "documents": context_result["documents"],
        "chunks": context_result["chunks"],
        "tables": context_result["tables"],
        "semantic_context": semantic_context,
        "retrieval_meta": retrieval_meta,
        "has_context": has_context,
    }


def build_doc_answer_for_question(
    db,
    workspace_id: str,
    question: str,
    max_chunks: int = 10,
    max_tables: int = 5,
    document_name: Optional[str] = None,
) -> dict:
    ctx_result = build_doc_context_for_question(
        db=db,
        workspace_id=workspace_id,
        question=question,
        max_chunks_total=max_chunks,
        max_tables_total=max_tables,
        document_name=document_name,
    )
    if not ctx_result["has_context"]:
        answer = "The provided documents do not contain enough information to answer this question."
    else:
        semantic_str = _fetch_unstructured_semantic_context(db, workspace_id)["context_str"]
        llm_context = _build_llm_context_string(
            ctx_result["documents"], ctx_result["chunks"], ctx_result["tables"], semantic_str
        )
        answer = generate_answer(question=question, context=llm_context)
    return {
        "question": question,
        "workspace_id": workspace_id,
        "answer": answer,
        "documents": ctx_result["documents"],
        "chunks": ctx_result["chunks"],
        "tables": ctx_result["tables"],
        "semantic_context": ctx_result["semantic_context"],
        "retrieval_meta": ctx_result["retrieval_meta"],
        "has_context": ctx_result["has_context"],
    }
