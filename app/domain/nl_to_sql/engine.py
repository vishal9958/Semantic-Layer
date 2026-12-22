"""
NLToSQLEngine — wires together retrieval, generation, and narrative.
All store/session dependencies are injected; no module-level singletons.
"""
import asyncio
import logging
import time
from typing import Any, Callable, Dict, List, Optional

from app.domain.nl_to_sql.generator import generate_sql_with_retry
from app.domain.nl_to_sql.narrative import generate_narrative
from app.domain.nl_to_sql.retrieval import build_query_context, build_query_context_deterministic

logger = logging.getLogger(__name__)


class NLToSQLEngine:
    """
    Injected dependencies:
      workspace_id        — workspace scope for all searches
      llm_builder         — callable() -> LangChain BaseChatModel
      tables_loader       — callable() -> list[TableInfo]  (MySQL fallback)
      ontology_loader     — callable() -> dict{terms, business_rules, tribal_knowledge, query_examples}
      connection_resolver — callable(source_connection_id: str) -> ConnectionConfig | None
      default_db_config   — ConnectionConfig for the primary connection
      progress_callback   — optional async callable(event: dict)
    """

    def __init__(
        self,
        workspace_id: str,
        llm_builder: Callable,
        tables_loader: Callable,
        default_db_config,
        ontology_loader: Optional[Callable] = None,
        connection_resolver: Optional[Callable] = None,
        progress_callback: Optional[Callable] = None,
        deterministic_intent_extraction: Optional[bool] = None,
    ):
        self.workspace_id = workspace_id
        self.llm_builder = llm_builder
        self.tables_loader = tables_loader
        self.default_db_config = default_db_config
        self.ontology_loader = ontology_loader
        self.connection_resolver = connection_resolver
        self.progress_callback = progress_callback
        self.deterministic_intent_extraction = deterministic_intent_extraction

    async def _emit(self, event: dict):
        if self.progress_callback:
            try:
                result = self.progress_callback(event)
                if asyncio.iscoroutine(result):
                    await result
            except Exception:
                pass

    async def run(self, question: str) -> Dict[str, Any]:
        start_time = time.time()

        from app.core.config import settings
        use_deterministic = (
            self.deterministic_intent_extraction
            if self.deterministic_intent_extraction is not None
            else settings.DETERMINISTIC_INTENT_EXTRACTION
        )
        context_fn = (
            build_query_context_deterministic if use_deterministic
            else build_query_context
        )
        raw_ctx = await context_fn(
            question=question,
            workspace_id=self.workspace_id,
            llm_builder=self.llm_builder,
            tables_loader=self.tables_loader,
            ontology_loader=self.ontology_loader,
            emit=self._emit,
        )

        selected_table_objects: list = raw_ctx["selected_tables"]
        matched_terms: list = raw_ctx["matched_terms"]
        always_never_rules: list = raw_ctx["business_rules"]
        relevant_tribal: list = raw_ctx["tribal_knowledge"]
        matched_examples: list = raw_ctx["matched_examples"]
        active_relationships: list = raw_ctx["relationships"]
        # Only present when build_query_context_deterministic ran; None/[] otherwise
        # — sql_generation_prompt's intent block is omitted entirely in that case.
        grain = raw_ctx.get("grain")
        time_period = raw_ctx.get("time_period")
        ranking = raw_ctx.get("ranking")
        unavailable_at_requested_grain = raw_ctx.get("unavailable_at_requested_grain") or []

        # Resolve DB config from selected tables' source_connection_id
        db_config = self.default_db_config
        if self.connection_resolver and selected_table_objects:
            from collections import Counter
            src_ids = [
                getattr(t, "source_connection_id", None)
                for t in selected_table_objects
                if getattr(t, "source_connection_id", None)
            ]
            if src_ids:
                best_src_id = Counter(src_ids).most_common(1)[0][0]
                resolved = self.connection_resolver(best_src_id)
                if resolved is not None:
                    logger.info(f"[NLToSQL] Resolved connection from selected tables: {best_src_id}")
                    db_config = resolved

        # Step 7 — SQL generation with retry
        await self._emit({"type": "step", "step": 7, "name": "sql_generation",
                          "status": "running", "message": "Generating SQL query…"})

        gen_kwargs = dict(
            question=question,
            selected_tables=selected_table_objects,
            relationships=active_relationships,
            matched_terms=matched_terms,
            business_rules=always_never_rules,
            query_examples=matched_examples,
            tribal_knowledge=relevant_tribal,
            db_config=db_config,
            llm_builder=self.llm_builder,
            grain=grain,
            time_period=time_period,
            ranking=ranking,
            unavailable_at_requested_grain=unavailable_at_requested_grain,
        )
        sql, results, row_count, attempts, last_error = await generate_sql_with_retry(**gen_kwargs)

        if last_error:
            await self._emit({"type": "step", "step": 7, "name": "sql_generation",
                              "status": "error",
                              "message": f"SQL failed after {attempts} attempt(s)",
                              "data": {"sql": sql, "attempts": attempts, "error": last_error}})
        else:
            await self._emit({"type": "step", "step": 7, "name": "sql_generation",
                              "status": "done",
                              "message": f"SQL generated and executed — {row_count} row{'s' if row_count != 1 else ''} returned",
                              "data": {"sql": sql, "row_count": row_count, "attempts": attempts}})

        # Step 8 — Narrative
        narrative = ""
        if not last_error and results:
            await self._emit({"type": "step", "step": 8, "name": "narrative",
                              "status": "running", "message": "Generating business narrative…"})
            narrative = await generate_narrative(
                question=question,
                sql=sql,
                results=results,
                matched_terms=matched_terms,
                row_count=row_count,
                llm_builder=self.llm_builder,
            )
            await self._emit({"type": "step", "step": 8, "name": "narrative",
                              "status": "done", "message": "Narrative ready"})

        elapsed_ms = int((time.time() - start_time) * 1000)

        return {
            "question": question,
            "sql": sql,
            "results": results,
            "row_count": row_count,
            "narrative": narrative,
            "execution_error": last_error,
            "context_used": {
                "tables_selected": [
                    f"{t.schema_name}.{t.table_name}"
                    if hasattr(t, "schema_name") and t.schema_name
                    else t.table_name
                    for t in selected_table_objects
                ],
                "ontology_terms_matched": [
                    {"term": t.term, "category": t.category, "formula": getattr(t, "formula", None)}
                    for t in matched_terms
                ],
                "rules_applied": [
                    {"type": r.rule_type, "rule": r.rule, "applies_to": getattr(r, "applies_to", []) or []}
                    for r in always_never_rules
                ],
                "examples_used": [
                    {"question": e.natural_language, "matched": True}
                    for e in matched_examples
                ],
                "tribal_knowledge_applied": [
                    {"title": tk.title, "scope": tk.scope, "content": tk.content}
                    for tk in relevant_tribal
                ],
                "grain": grain,
                "time_period": time_period,
                "ranking": ranking,
                "unavailable_at_requested_grain": unavailable_at_requested_grain,
            },
            "attempts": attempts,
            "execution_time_ms": elapsed_ms,
        }
