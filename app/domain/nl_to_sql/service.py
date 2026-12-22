"""
Service layer: assembles injected dependencies and runs the NL-to-SQL engine.
"""
import logging
from typing import Any, Callable, Dict, Optional

from sqlalchemy.orm import Session

from app.domain.nl_to_sql.engine import NLToSQLEngine

logger = logging.getLogger(__name__)


def _build_tables_loader(db: Session, workspace_id: str, connection_id: str) -> Callable:
    def loader():
        from app.domain.connection.crud import deserialize_db_table, list_db_tables
        rows = list_db_tables(db, connection_id=connection_id, workspace_id=workspace_id)
        return [deserialize_db_table(r) for r in rows]
    return loader


def _build_ontology_loader(db: Session, workspace_id: str) -> Callable:
    def loader():
        from app.domain.ontology.crud import list_rules, list_terms, list_tribal, list_examples
        terms = [t for t in list_terms(db, workspace_id) if getattr(t, "is_active", True)]
        rules = [r for r in list_rules(db, workspace_id) if getattr(r, "is_active", True)]
        tribal = [tk for tk in list_tribal(db, workspace_id) if getattr(tk, "is_active", True)]
        examples = [e for e in list_examples(db, workspace_id) if getattr(e, "is_active", True)]
        return {
            "terms": terms,
            "business_rules": rules,
            "tribal_knowledge": tribal,
            "query_examples": examples,
        }
    return loader


def _build_connection_resolver(db: Session) -> Callable:
    def resolver(source_connection_id: str):
        from app.domain.connection.crud import get_connection
        from app.domain.connection.service import _build_config
        row = get_connection(db, source_connection_id)
        if row is None:
            return None
        try:
            return _build_config(row)
        except Exception as e:
            logger.warning(f"connection_resolver failed for {source_connection_id}: {e}")
            return None
    return resolver


async def run_nl_to_sql(
    question: str,
    workspace_id: str,
    connection_id: str,
    db: Session,
    progress_callback: Optional[Callable] = None,
) -> Dict[str, Any]:
    from app.domain.connection.crud import get_connection
    from app.domain.connection.service import _build_config
    from app.llm.orchestrator import build_llm

    connection_row = get_connection(db, connection_id)
    if connection_row is None:
        raise ValueError(f"Connection {connection_id!r} not found")

    try:
        default_db_config = _build_config(connection_row)
    except Exception as e:
        raise ValueError(f"Failed to build db config for connection {connection_id!r}: {e}") from e

    from app.domain.workspace.crud import get_workspace_flags
    flags = get_workspace_flags(db, workspace_id)

    engine = NLToSQLEngine(
        workspace_id=workspace_id,
        llm_builder=build_llm,
        tables_loader=_build_tables_loader(db, workspace_id, connection_id),
        default_db_config=default_db_config,
        ontology_loader=_build_ontology_loader(db, workspace_id),
        connection_resolver=_build_connection_resolver(db),
        progress_callback=progress_callback,
        deterministic_intent_extraction=flags["deterministic_intent_extraction"],
    )

    return await engine.run(question)


async def build_query_context_only(
    db: Session,
    workspace_id: str,
    question: str,
    timeout: float = 30.0,
) -> Dict[str, Any]:
    """
    Runs retrieval steps 1-7 only (no SQL generation/execution).
    Used by the MCP context endpoint. Tables are loaded across all connections
    for the workspace.
    """
    import asyncio
    from app.domain.connection.crud import deserialize_db_table, list_db_tables_by_workspace
    from app.domain.nl_to_sql.retrieval import build_query_context, build_query_context_deterministic
    from app.domain.workspace.crud import get_workspace_flags
    from app.llm.orchestrator import build_llm

    def tables_loader():
        rows = list_db_tables_by_workspace(db, workspace_id)
        return [deserialize_db_table(r) for r in rows]

    async def _noop_emit(_event):
        pass

    flags = get_workspace_flags(db, workspace_id)
    context_fn = (
        build_query_context_deterministic if flags["deterministic_intent_extraction"]
        else build_query_context
    )

    return await asyncio.wait_for(
        context_fn(
            question=question,
            workspace_id=workspace_id,
            llm_builder=build_llm,
            tables_loader=tables_loader,
            ontology_loader=_build_ontology_loader(db, workspace_id),
            emit=_noop_emit,
        ),
        timeout=timeout,
    )
