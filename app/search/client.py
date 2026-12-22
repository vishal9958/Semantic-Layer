"""
Azure AI Search client for EDI Semantic Layer.

Manages 5 indexes:
  - ontology-terms       → Step 1: business term matching
  - table-descriptions   → Step 2: table pre-selection (vector pre-filter before LLM)
  - business-rules       → Step 3a: rule retrieval
  - tribal-knowledge     → Step 3b: institutional knowledge retrieval
  - query-examples       → Step 4: similar example matching

All searches filter `is_active eq true and workspace_id eq '<id>'`.
If AZURE_SEARCH_ENDPOINT is empty the client is a no-op.
"""
import logging
from typing import Any, List, Optional

from app.core.config import settings

# Generic single-word synonyms that appear across many unrelated KPI terms
# (e.g. "rate", "share", "trend"). Indexing these into the keyword-searchable
# synonyms_text field lets BM25 give an unrelated KPI a strong keyword hit
# just because the user's question happens to contain that one common word
# (e.g. "churn rate" boosts every "*Rate" KPI in hybrid RRF scoring, not just
# Churn Rate). Multi-word synonyms (e.g. "click-through rate") are unaffected
# since the whole phrase is still specific.
_GENERIC_SYNONYM_STOPLIST = {
    "rate", "share", "trend", "score", "index", "ratio", "level",
    "count", "total", "value", "average", "avg", "growth", "change",
    "rank", "band", "flag", "amount", "metric", "kpi", "volume",
    "number", "percentage", "percent", "size", "frequency",
}


def _cosine_similarity(a: List[float], b: List[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = sum(x * x for x in a) ** 0.5
    norm_b = sum(y * y for y in b) ** 0.5
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return dot / (norm_a * norm_b)


def _filter_generic_synonyms(synonyms: Optional[List[str]]) -> List[str]:
    """Drop synonyms that are just a single generic business word — keep
    multi-word phrases and specific single-word synonyms intact."""
    if not synonyms:
        return []
    return [
        s for s in synonyms
        if s and (len(s.split()) > 1 or s.strip().lower() not in _GENERIC_SYNONYM_STOPLIST)
    ]
from app.search.indexes import (
    _make_index,
    _ontology_terms_fields,
    _table_descriptions_fields,
    _business_rules_fields,
    _tribal_knowledge_fields,
    _query_examples_fields,
    _doc_chunks_fields,
    _doc_tables_fields,
    _doc_profiles_fields,
    _vector_dims,
    DOC_CHUNKS_INDEX,
    DOC_TABLES_INDEX,
    DOC_PROFILES_INDEX,
)
from app.search.serializers import _table_to_json, _table_from_json

logger = logging.getLogger(__name__)


class AzureSearchClient:
    """
    Thin wrapper around azure-search-documents.
    Call is_configured() first — returns False when AZURE_SEARCH_ENDPOINT is empty,
    causing callers to fall back to the legacy substring/rapidfuzz logic.
    """

    def __init__(self):
        self._endpoint = settings.AZURE_SEARCH_ENDPOINT.rstrip("/") if settings.AZURE_SEARCH_ENDPOINT else ""
        self._key = settings.AZURE_SEARCH_KEY
        self._index_client: Optional[Any] = None
        self._search_clients: dict = {}
        self._embed_client: Optional[Any] = None

    # ── Configuration ──────────────────────────────────────────────────────────

    def is_configured(self) -> bool:
        return bool(self._endpoint and self._key)

    def _credential(self):
        from azure.core.credentials import AzureKeyCredential
        return AzureKeyCredential(self._key)

    def _index_mgr(self):
        from azure.search.documents.indexes import SearchIndexClient
        if self._index_client is None:
            self._index_client = SearchIndexClient(self._endpoint, self._credential())
        return self._index_client

    def _search_client(self, index_name: str):
        from azure.search.documents import SearchClient
        if index_name not in self._search_clients:
            self._search_clients[index_name] = SearchClient(
                self._endpoint, index_name, self._credential()
            )
        return self._search_clients[index_name]

    # ── Index creation ─────────────────────────────────────────────────────────

    def _index_defs(self):
        return [
            (settings.AZURE_SEARCH_ONTOLOGY_TERMS_INDEX,     _ontology_terms_fields()),
            (settings.AZURE_SEARCH_TABLE_DESCRIPTIONS_INDEX, _table_descriptions_fields()),
            (settings.AZURE_SEARCH_BUSINESS_RULES_INDEX,     _business_rules_fields()),
            (settings.AZURE_SEARCH_TRIBAL_KNOWLEDGE_INDEX,   _tribal_knowledge_fields()),
            (settings.AZURE_SEARCH_QUERY_EXAMPLES_INDEX,     _query_examples_fields()),
            (DOC_CHUNKS_INDEX,                               _doc_chunks_fields()),
            (DOC_TABLES_INDEX,                               _doc_tables_fields()),
            (DOC_PROFILES_INDEX,                             _doc_profiles_fields()),
        ]

    def warm_up(self) -> None:
        """Open connections at startup so the first real query doesn't pay cold TLS setup."""
        if not self.is_configured():
            return
        try:
            vec = self._embed("warmup")
        except Exception:
            return
        for name in (
            settings.AZURE_SEARCH_ONTOLOGY_TERMS_INDEX,
            settings.AZURE_SEARCH_TABLE_DESCRIPTIONS_INDEX,
            settings.AZURE_SEARCH_BUSINESS_RULES_INDEX,
            settings.AZURE_SEARCH_TRIBAL_KNOWLEDGE_INDEX,
            settings.AZURE_SEARCH_QUERY_EXAMPLES_INDEX,
        ):
            try:
                self._vector_search(name, vec, "__warmup__", 1)
            except Exception:
                pass

    async def create_indexes(self) -> None:
        """Create indexes that don't exist yet. Does NOT update existing indexes."""
        if not self.is_configured():
            logger.info("Azure AI Search not configured — skipping index creation")
            return
        try:
            mgr = self._index_mgr()
            existing = {idx.name for idx in mgr.list_indexes()}
            for name, fields in self._index_defs():
                if name not in existing:
                    mgr.create_index(_make_index(name, fields))
                    logger.info(f"Created Azure AI Search index: {name}")
                else:
                    logger.debug(f"Index already exists: {name}")
        except Exception as e:
            logger.error(f"Failed to create Azure AI Search indexes: {e}")

    def update_index_schemas(self) -> dict:
        """Non-destructively add new fields to existing indexes (create-or-update)."""
        if not self.is_configured():
            return {"error": "Azure AI Search not configured"}
        mgr = self._index_mgr()
        results = {}
        for name, fields in self._index_defs():
            try:
                mgr.create_or_update_index(_make_index(name, fields))
                self._search_clients.pop(name, None)
                results[name] = "updated"
            except Exception as e:
                results[name] = f"error: {e}"
        return results

    async def recreate_indexes(self) -> dict:
        """Drop ALL indexes and recreate them. WARNING: all indexed documents are deleted."""
        if not self.is_configured():
            return {"error": "Azure AI Search not configured"}
        mgr = self._index_mgr()
        results = {}
        for name, fields in self._index_defs():
            try:
                existing = {idx.name for idx in mgr.list_indexes()}
                if name in existing:
                    mgr.delete_index(name)
                    logger.info(f"Dropped index: {name}")
                mgr.create_index(_make_index(name, fields))
                logger.info(f"Recreated index: {name}")
                results[name] = "recreated"
                self._search_clients.pop(name, None)
            except Exception as e:
                logger.error(f"Failed to recreate index {name}: {e}")
                results[name] = f"error: {e}"
        return results

    # ── Embedding ──────────────────────────────────────────────────────────────

    def _embed_client_get(self):
        if self._embed_client is None:
            from openai import AzureOpenAI
            self._embed_client = AzureOpenAI(
                api_key=settings.azure_openai_api_key,
                azure_endpoint=settings.azure_openai_endpoint or "",
                api_version=settings.azure_openai_api_version or "2024-08-01-preview",
            )
        return self._embed_client

    def _embed(self, text: str) -> List[float]:
        client = self._embed_client_get()
        response = client.embeddings.create(
            input=text,
            model=settings.AZURE_OPENAI_EMBEDDING_DEPLOYMENT,
        )
        return response.data[0].embedding

    def embed(self, text: str) -> List[float]:
        """Public: embed a question once, reuse across search_* calls. Returns [] on failure."""
        if not self.is_configured():
            return []
        try:
            return self._embed(text)
        except Exception as e:
            logger.error(f"embed failed: {e}")
            return []

    # ── Vector search helper ───────────────────────────────────────────────────

    def _vector_search(
        self,
        index_name: str,
        vector: List[float],
        workspace_id: str,
        top: int,
        extra_filter: str = "",
        search_text: Optional[str] = None,
    ) -> list:
        from azure.search.documents.models import VectorizedQuery
        base_filter = f"is_active eq true and workspace_id eq '{workspace_id}'"
        combined = f"({base_filter}) and ({extra_filter})" if extra_filter else base_filter

        client = self._search_client(index_name)
        # Hybrid search (search_text + vector) is used for RECALL only — keyword
        # matching catches exact term/acronym hits (e.g. "ROAS") that embeddings
        # alone might rank lower. Its @search.score is an RRF fusion of BM25 +
        # vector rank, NOT a relevance measure: shared domain vocabulary (e.g.
        # "spend", "rate") in a natural-language question gives every KPI whose
        # NAME contains that word a keyword hit, regardless of relevance.
        #
        # Callers should not trust this raw score for cutoff decisions — use
        # _rescore_by_cosine() below to get a genuine relevance signal.
        results = client.search(
            search_text=search_text,
            vector_queries=[
                VectorizedQuery(vector=vector, k_nearest_neighbors=top, fields="content_vector")
            ],
            filter=combined,
            top=top,
        )
        return [dict(r) for r in results]

    def _embed_batch(self, texts: List[str]) -> List[List[float]]:
        if not texts:
            return []
        client = self._embed_client_get()
        response = client.embeddings.create(
            input=texts,
            model=settings.AZURE_OPENAI_EMBEDDING_DEPLOYMENT,
        )
        return [d.embedding for d in response.data]

    def _rescore_by_cosine(self, query_vector: List[float], docs: List[dict], text_fn) -> None:
        """Overwrite each doc's @search.score with genuine cosine similarity between
        the question vector and a freshly-embedded reconstruction of the doc's own
        text (via text_fn). Mutates docs in place.

        This does NOT rely on Azure returning the document's stored content_vector
        (unreliable to retrieve back through search results) — it re-embeds each
        candidate's text directly, batched into a single embeddings call, and
        compares it locally. Immune to the keyword-overlap pollution in the raw
        hybrid @search.score.
        """
        if not docs or not query_vector:
            return
        texts = [text_fn(d) for d in docs]
        try:
            vectors = self._embed_batch(texts)
        except Exception as e:
            logger.error(f"_rescore_by_cosine embed failed: {e}")
            return
        for d, v in zip(docs, vectors):
            d["@search.score"] = _cosine_similarity(query_vector, v)

    # ── Write — Terms ──────────────────────────────────────────────────────────

    def upsert_term(self, workspace_id: str, term) -> None:
        if not self.is_configured():
            return
        try:
            import json as _json
            meaningful_synonyms = _filter_generic_synonyms(term.synonyms)
            text = " ".join(filter(None, [
                term.term,
                " ".join(meaningful_synonyms),
                term.definition or "",
                getattr(term, "formula", None) or "",
                getattr(term, "condition", None) or "",
            ]))
            mappings = [
                m.model_dump() if hasattr(m, "model_dump") else m
                for m in (getattr(term, "table_mappings", None) or [])
            ]
            doc = {
                "id": f"term-{workspace_id}-{term.id}",
                "workspace_id": workspace_id,
                "term_id": term.id,
                "term": term.term,
                "synonyms_text": " ".join(meaningful_synonyms),
                "definition": term.definition or "",
                "formula": getattr(term, "formula", None) or "",
                "condition": getattr(term, "condition", None) or "",
                "category": getattr(term, "category", "") or "",
                "data_scope": getattr(term, "data_scope", "structured") or "structured",
                "is_active": getattr(term, "is_active", True),
                "table_mappings_json": _json.dumps(mappings),
                "content_vector": self._embed(text),
            }
            self._search_client(settings.AZURE_SEARCH_ONTOLOGY_TERMS_INDEX).upload_documents([doc])
        except Exception as e:
            logger.error(f"upsert_term failed: {e}")

    def delete_term(self, workspace_id: str, term_id: str) -> None:
        if not self.is_configured():
            return
        try:
            self._search_client(settings.AZURE_SEARCH_ONTOLOGY_TERMS_INDEX).delete_documents(
                [{"id": f"term-{workspace_id}-{term_id}"}]
            )
        except Exception as e:
            logger.error(f"delete_term failed: {e}")

    def delete_all_terms(self, workspace_id: str) -> int:
        """
        Remove every ontology-term document for a workspace from the index and
        return how many were deleted. Selects by the workspace_id filter rather
        than by the DB's term ids, so it also clears orphaned documents left by
        terms that were removed from the DB without the index being cleaned up.

        Unlike delete_term, this raises on failure — the caller needs to know the
        index wasn't actually emptied (the operation is idempotent, so a retry is
        safe). Returns 0 without doing anything if Azure Search isn't configured.
        """
        if not self.is_configured():
            return 0
        client = self._search_client(settings.AZURE_SEARCH_ONTOLOGY_TERMS_INDEX)
        seen: set = set()
        while True:
            ids = [
                r["id"] for r in client.search(
                    search_text="*",
                    filter=f"workspace_id eq '{workspace_id}'",
                    select=["id"],
                    top=1000,
                )
            ]
            # The index can briefly keep returning documents that were just
            # deleted — only act on ids not already handled, so this terminates.
            new_ids = [i for i in ids if i not in seen]
            if not new_ids:
                break
            results = client.delete_documents([{"id": i} for i in new_ids])
            failed = [r.key for r in results if not r.succeeded]
            if failed:
                raise RuntimeError(f"Azure Search failed to delete {len(failed)} term document(s)")
            seen.update(new_ids)
        return len(seen)

    # ── Write — Business Rules ─────────────────────────────────────────────────

    def upsert_rule(self, workspace_id: str, rule) -> None:
        if not self.is_configured():
            return
        try:
            applies = getattr(rule, "applies_to", []) or []
            text = f"{rule.rule_type}: {rule.rule}. Applies to: {', '.join(applies)}"
            doc = {
                "id": f"rule-{workspace_id}-{rule.id}",
                "workspace_id": workspace_id,
                "rule_id": rule.id,
                "rule": rule.rule,
                "rule_type": rule.rule_type,
                "applies_to": applies,
                "data_scope": getattr(rule, "data_scope", "structured") or "structured",
                "is_active": getattr(rule, "is_active", True),
                "content_vector": self._embed(text),
            }
            self._search_client(settings.AZURE_SEARCH_BUSINESS_RULES_INDEX).upload_documents([doc])
        except Exception as e:
            logger.error(f"upsert_rule failed: {e}")

    def delete_by_filter(self, index_name: str, filter_expr: str) -> None:
        """
        Bulk-delete every document in an index matching an OData filter (e.g.
        "workspace_id eq '<id>'"). Paginated, with a safety cap. Used for
        workspace/source-level cascade cleanup — no-ops if not configured.
        """
        if not self.is_configured():
            return
        try:
            sc = self._search_client(index_name)
            skip = 0
            while True:
                results = sc.search(
                    search_text="*",
                    filter=filter_expr,
                    select=["id"],
                    top=1000,
                    skip=skip,
                )
                ids = [{"id": r["id"]} for r in results if r.get("id")]
                if not ids:
                    break
                sc.delete_documents(documents=ids)
                skip += 1000
                if skip > 500_000:
                    logger.warning(f"Safety cap reached while deleting from {index_name}")
                    break
        except Exception as e:
            logger.error(f"delete_by_filter failed for {index_name} ({filter_expr}): {e}")

    def delete_table(self, workspace_id: str, full_name: str) -> None:
        if not self.is_configured():
            return
        try:
            safe_id = full_name.replace(".", "_")
            self._search_client(settings.AZURE_SEARCH_TABLE_DESCRIPTIONS_INDEX).delete_documents(
                [{"id": f"table-{workspace_id}-{safe_id}"}]
            )
        except Exception as e:
            logger.error(f"delete_table failed: {e}")

    def delete_rule(self, workspace_id: str, rule_id: str) -> None:
        if not self.is_configured():
            return
        try:
            self._search_client(settings.AZURE_SEARCH_BUSINESS_RULES_INDEX).delete_documents(
                [{"id": f"rule-{workspace_id}-{rule_id}"}]
            )
        except Exception as e:
            logger.error(f"delete_rule failed: {e}")

    # ── Write — Tribal Knowledge ───────────────────────────────────────────────

    def upsert_tribal(self, workspace_id: str, entry) -> None:
        if not self.is_configured():
            return
        try:
            applies = getattr(entry, "applies_to", []) or []
            text = f"{entry.title}: {entry.content}. Applies to: {', '.join(applies)}"
            doc = {
                "id": f"tribal-{workspace_id}-{entry.id}",
                "workspace_id": workspace_id,
                "entry_id": entry.id,
                "title": entry.title,
                "content": entry.content,
                "scope": getattr(entry, "scope", "global") or "global",
                "applies_to": applies,
                "time_range": getattr(entry, "time_range", None) or "",
                "data_scope": getattr(entry, "data_scope", "both") or "both",
                "is_active": getattr(entry, "is_active", True),
                "content_vector": self._embed(text),
            }
            self._search_client(settings.AZURE_SEARCH_TRIBAL_KNOWLEDGE_INDEX).upload_documents([doc])
        except Exception as e:
            logger.error(f"upsert_tribal failed: {e}")

    def delete_tribal(self, workspace_id: str, entry_id: str) -> None:
        if not self.is_configured():
            return
        try:
            self._search_client(settings.AZURE_SEARCH_TRIBAL_KNOWLEDGE_INDEX).delete_documents(
                [{"id": f"tribal-{workspace_id}-{entry_id}"}]
            )
        except Exception as e:
            logger.error(f"delete_tribal failed: {e}")

    # ── Write — Query Examples ─────────────────────────────────────────────────

    def upsert_example(self, workspace_id: str, example) -> None:
        if not self.is_configured():
            return
        try:
            doc = {
                "id": f"example-{workspace_id}-{example.id}",
                "workspace_id": workspace_id,
                "example_id": example.id,
                "natural_language": example.natural_language,
                "sql_text": example.sql or "",
                "tags": getattr(example, "tags", []) or [],
                "tables_involved": getattr(example, "tables_involved", []) or [],
                "is_active": getattr(example, "is_active", True),
                "content_vector": self._embed(example.natural_language),
            }
            self._search_client(settings.AZURE_SEARCH_QUERY_EXAMPLES_INDEX).upload_documents([doc])
        except Exception as e:
            logger.error(f"upsert_example failed: {e}")

    def delete_example(self, workspace_id: str, example_id: str) -> None:
        if not self.is_configured():
            return
        try:
            self._search_client(settings.AZURE_SEARCH_QUERY_EXAMPLES_INDEX).delete_documents(
                [{"id": f"example-{workspace_id}-{example_id}"}]
            )
        except Exception as e:
            logger.error(f"delete_example failed: {e}")

    # ── Write — Table Descriptions (bulk) ─────────────────────────────────────

    def index_table_descriptions(self, workspace_id: str, tables: list) -> None:
        if not self.is_configured():
            return
        try:
            docs = []
            for table in tables:
                col_descs = " ".join(
                    c.description or "" for c in (table.columns or []) if c.description
                )
                text = " ".join(filter(None, [
                    table.table_name,
                    table.description or "",
                    table.kpi_summary or "",
                    table.business_domain or "",
                    col_descs,
                ]))
                schema = getattr(table, "schema_name", "") or ""
                full_name = f"{schema}.{table.table_name}" if schema else table.table_name
                safe_id = full_name.replace(".", "_")
                docs.append({
                    "id": f"table-{workspace_id}-{safe_id}",
                    "workspace_id": workspace_id,
                    "schema_name": schema,
                    "table_name": table.table_name,
                    "full_name": full_name,
                    "description": table.description or "",
                    "kpi_summary": table.kpi_summary or "",
                    "business_domain": table.business_domain or "",
                    "column_descriptions": col_descs,
                    "is_active": getattr(table, "is_active", True),
                    "table_json": _table_to_json(table),
                    "content_vector": self._embed(text) if text.strip() else [0.0] * _vector_dims(),
                })
            if docs:
                self._search_client(settings.AZURE_SEARCH_TABLE_DESCRIPTIONS_INDEX).upload_documents(docs)
                logger.info(f"Indexed {len(docs)} table descriptions for workspace {workspace_id}")
        except Exception as e:
            logger.error(f"index_table_descriptions failed: {e}")

    def upsert_table(self, workspace_id: str, table) -> None:
        """Update a single table's document (e.g. after toggling is_active)."""
        if not self.is_configured():
            return
        try:
            schema = getattr(table, "schema_name", "") or ""
            full_name = f"{schema}.{table.table_name}" if schema else table.table_name
            safe_id = full_name.replace(".", "_")
            col_descs = " ".join(
                c.description or "" for c in (table.columns or []) if c.description
            )
            text = " ".join(filter(None, [
                table.table_name,
                table.description or "",
                table.kpi_summary or "",
                table.business_domain or "",
                col_descs,
            ]))
            doc = {
                "id": f"table-{workspace_id}-{safe_id}",
                "workspace_id": workspace_id,
                "schema_name": schema,
                "table_name": table.table_name,
                "full_name": full_name,
                "description": table.description or "",
                "kpi_summary": table.kpi_summary or "",
                "business_domain": table.business_domain or "",
                "column_descriptions": col_descs,
                "is_active": getattr(table, "is_active", True),
                "table_json": _table_to_json(table),
                "content_vector": self._embed(text) if text.strip() else [0.0] * _vector_dims(),
            }
            self._search_client(settings.AZURE_SEARCH_TABLE_DESCRIPTIONS_INDEX).upload_documents([doc])
        except Exception as e:
            logger.error(f"upsert_table failed: {e}")

    # ── Write — Bulk active flag update ───────────────────────────────────────

    def bulk_update_active(self, workspace_id: str, items: list) -> int:
        """
        Efficiently sync is_active for multiple items without re-embedding.
        items: [{ "type": "term"|"rule"|"tribal"|"example"|"table",
                  "id": str, "is_active": bool }]
        Uses merge action — only updates is_active, leaves vectors intact.
        Returns count of docs updated.
        """
        if not self.is_configured():
            return 0

        by_index: dict = {}
        prefix_map = {
            "term":    (settings.AZURE_SEARCH_ONTOLOGY_TERMS_INDEX,     "term"),
            "rule":    (settings.AZURE_SEARCH_BUSINESS_RULES_INDEX,     "rule"),
            "tribal":  (settings.AZURE_SEARCH_TRIBAL_KNOWLEDGE_INDEX,   "tribal"),
            "example": (settings.AZURE_SEARCH_QUERY_EXAMPLES_INDEX,     "example"),
            "table":   (settings.AZURE_SEARCH_TABLE_DESCRIPTIONS_INDEX, "table"),
        }

        for item in items:
            entity_type = item.get("type")
            entity_id = item.get("id", "")
            is_active = item.get("is_active", True)
            if entity_type not in prefix_map:
                continue
            index_name, prefix = prefix_map[entity_type]
            if entity_type == "table":
                safe_id = entity_id.replace(".", "_")
                doc_id = f"{prefix}-{workspace_id}-{safe_id}"
            else:
                doc_id = f"{prefix}-{workspace_id}-{entity_id}"
            by_index.setdefault(index_name, []).append({"id": doc_id, "is_active": is_active})

        updated = 0
        for index_name, docs in by_index.items():
            try:
                self._search_client(index_name).merge_documents(docs)
                updated += len(docs)
            except Exception as e:
                logger.error(f"bulk_update_active failed for index {index_name}: {e}")
        return updated

    # ── Read — Search methods ──────────────────────────────────────────────────

    def search_terms(self, question: str, workspace_id: str, top: int = 10,
                     vector: Optional[List[float]] = None,
                     data_scope_in: Optional[List[str]] = None) -> list:
        if not self.is_configured():
            return []
        try:
            import json as _json
            vector = vector if vector is not None else self._embed(question)
            extra = ""
            if data_scope_in:
                parts = " or ".join(f"data_scope eq '{s}'" for s in data_scope_in)
                extra = f"({parts})"
            results = self._vector_search(
                settings.AZURE_SEARCH_ONTOLOGY_TERMS_INDEX, vector, workspace_id, top,
                extra_filter=extra,
                search_text=question,
            )
            out = []
            for r in results:
                try:
                    mappings = _json.loads(r.get("table_mappings_json") or "[]")
                except Exception:
                    mappings = []
                out.append({
                    "id": r.get("term_id", ""),
                    "term": r.get("term", ""),
                    "synonyms": r.get("synonyms_text", "").split() if r.get("synonyms_text") else [],
                    "definition": r.get("definition", ""),
                    "formula": r.get("formula", ""),
                    "condition": r.get("condition", ""),
                    "category": r.get("category", ""),
                    "data_scope": r.get("data_scope", "structured"),
                    "is_active": r.get("is_active", True),
                    "table_mappings": mappings,
                    "@search.score": r.get("@search.score", 0.0),
                })
            self._rescore_by_cosine(
                vector, out,
                text_fn=lambda o: " ".join(filter(None, [
                    o["term"], " ".join(o["synonyms"]), o["definition"], o["formula"], o["condition"],
                ])),
            )
            return out
        except Exception as e:
            logger.error(f"search_terms failed: {e}")
            return []

    def search_tables(self, question: str, workspace_id: str, top: int = 15,
                      vector: Optional[List[float]] = None) -> List[str]:
        if not self.is_configured():
            return []
        try:
            vector = vector if vector is not None else self._embed(question)
            results = self._vector_search(
                settings.AZURE_SEARCH_TABLE_DESCRIPTIONS_INDEX, vector, workspace_id, top
            )
            return [r["full_name"] for r in results if r.get("full_name")]
        except Exception as e:
            logger.error(f"search_tables failed: {e}")
            return []

    def search_tables_full(self, question: str, workspace_id: str, top: int = 15,
                           vector: Optional[List[float]] = None) -> list:
        """Like search_tables but returns full TableInfo objects from table_json."""
        if not self.is_configured():
            return []
        try:
            vector = vector if vector is not None else self._embed(question)
            results = self._vector_search(
                settings.AZURE_SEARCH_TABLE_DESCRIPTIONS_INDEX, vector, workspace_id, top
            )
            tables = []
            for r in results:
                tj = r.get("table_json")
                if tj:
                    t = _table_from_json(tj)
                    if t:
                        tables.append(t)
            return tables
        except Exception as e:
            logger.error(f"search_tables_full failed: {e}")
            return []

    def search_rules(self, question: str, workspace_id: str, top: int = 10,
                     vector: Optional[List[float]] = None,
                     data_scope_in: Optional[List[str]] = None) -> list:
        if not self.is_configured():
            return []
        try:
            vector = vector if vector is not None else self._embed(question)
            type_filter = "rule_type eq 'always' or rule_type eq 'never'"
            if data_scope_in:
                scope_parts = " or ".join(f"data_scope eq '{s}'" for s in data_scope_in)
                extra = f"({type_filter}) and ({scope_parts})"
            else:
                extra = type_filter
            results = self._vector_search(
                settings.AZURE_SEARCH_BUSINESS_RULES_INDEX, vector, workspace_id, top,
                extra_filter=extra,
                search_text=question,
            )
            out = [
                {
                    "id": r.get("rule_id", ""),
                    "rule": r.get("rule", ""),
                    "rule_type": r.get("rule_type", "always"),
                    "applies_to": r.get("applies_to", []),
                    "data_scope": r.get("data_scope", "structured"),
                    "is_active": r.get("is_active", True),
                    "@search.score": r.get("@search.score", 0.0),
                }
                for r in results
            ]
            self._rescore_by_cosine(vector, out, text_fn=lambda o: o["rule"])
            return out
        except Exception as e:
            logger.error(f"search_rules failed: {e}")
            return []

    def search_tribal(self, question: str, workspace_id: str, top: int = 5,
                      vector: Optional[List[float]] = None,
                      data_scope_in: Optional[List[str]] = None) -> list:
        if not self.is_configured():
            return []
        try:
            vector = vector if vector is not None else self._embed(question)
            extra = ""
            if data_scope_in:
                parts = " or ".join(f"data_scope eq '{s}'" for s in data_scope_in)
                extra = f"({parts})"
            results = self._vector_search(
                settings.AZURE_SEARCH_TRIBAL_KNOWLEDGE_INDEX, vector, workspace_id, top,
                extra_filter=extra,
                search_text=question,
            )
            out = [
                {
                    "id": r.get("entry_id", ""),
                    "title": r.get("title", ""),
                    "content": r.get("content", ""),
                    "scope": r.get("scope", "global"),
                    "applies_to": r.get("applies_to", []),
                    "time_range": r.get("time_range", None),
                    "data_scope": r.get("data_scope", "both"),
                    "is_active": r.get("is_active", True),
                    "@search.score": r.get("@search.score", 0.0),
                }
                for r in results
            ]
            self._rescore_by_cosine(
                vector, out, text_fn=lambda o: f"{o['title']} {o['content']}"
            )
            return out
        except Exception as e:
            logger.error(f"search_tribal failed: {e}")
            return []

    def search_examples(self, question: str, workspace_id: str, top: int = 3,
                        vector: Optional[List[float]] = None) -> list:
        if not self.is_configured():
            return []
        try:
            vector = vector if vector is not None else self._embed(question)
            results = self._vector_search(
                settings.AZURE_SEARCH_QUERY_EXAMPLES_INDEX, vector, workspace_id, top,
                search_text=question,
            )
            out = [
                {
                    "id": r.get("example_id", ""),
                    "natural_language": r.get("natural_language", ""),
                    "sql": r.get("sql_text", ""),
                    "tags": r.get("tags", []),
                    "tables_involved": r.get("tables_involved", []),
                    "is_active": r.get("is_active", True),
                    "@search.score": r.get("@search.score", 0.0),
                }
                for r in results
            ]
            self._rescore_by_cosine(vector, out, text_fn=lambda o: o["natural_language"])
            return out
        except Exception as e:
            logger.error(f"search_examples failed: {e}")
            return []

    # ── Status / diagnostics ───────────────────────────────────────────────────

    def get_index_counts(self, workspace_id: str) -> dict:
        if not self.is_configured():
            return {"configured": False}
        counts = {}
        indexes = [
            ("terms",   settings.AZURE_SEARCH_ONTOLOGY_TERMS_INDEX),
            ("tables",  settings.AZURE_SEARCH_TABLE_DESCRIPTIONS_INDEX),
            ("rules",   settings.AZURE_SEARCH_BUSINESS_RULES_INDEX),
            ("tribal",  settings.AZURE_SEARCH_TRIBAL_KNOWLEDGE_INDEX),
            ("examples", settings.AZURE_SEARCH_QUERY_EXAMPLES_INDEX),
        ]
        for label, index_name in indexes:
            try:
                client = self._search_client(index_name)
                list(client.search(
                    search_text="*",
                    filter=f"workspace_id eq '{workspace_id}'",
                    select=["id"],
                    top=0,
                    include_total_count=True,
                ))
                counts[label] = client.get_document_count()
            except Exception as e:
                counts[label] = f"error: {e}"
        counts["configured"] = True
        return counts


# Singleton
azure_search_client = AzureSearchClient()
