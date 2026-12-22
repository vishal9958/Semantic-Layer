import asyncio
import logging
from typing import Optional

from sqlalchemy.orm import Session

from app.domain.connection.schemas import ConnectionTestRequest, ConnectionTestResponse
from app.domain.connection.types import ConnectionConfig, DBType, TableInfo
from app.extractors.db_extractor import get_extractor

logger = logging.getLogger(__name__)

_DB_TYPE_MAP = {
    "mysql": DBType.mysql,
    "postgresql": DBType.postgres,
    "sqlserver": DBType.sqlserver,
    "fabric": DBType.fabric,
}


def _build_config(connection) -> ConnectionConfig:
    db_type = _DB_TYPE_MAP.get(connection.db_type)
    if db_type is None:
        raise ValueError(f"Unsupported db_type: {connection.db_type}")
    return ConnectionConfig(
        db_type=db_type,
        host=connection.host,
        port=int(connection.port),
        database=connection.database_name,
        username=connection.username,
        password=connection.password,
        schema_prefix=connection.schema_prefix,
    )


def test_connection(data: ConnectionTestRequest) -> ConnectionTestResponse:
    extractor = None
    try:
        db_type = _DB_TYPE_MAP.get(data.db_type.value)
        if db_type is None:
            return ConnectionTestResponse(success=False, message=f"Unsupported db_type: {data.db_type}")
        config = ConnectionConfig(
            db_type=db_type,
            host=data.host,
            port=data.port,
            database=data.database_name,
            username=data.username,
            password=data.password,
            schema_prefix=data.schema_prefix,
        )
        extractor = get_extractor(config)
        ok = extractor.test_connection()
        if ok:
            return ConnectionTestResponse(success=True, message="Connection successful")
        return ConnectionTestResponse(success=False, message="Connection failed — check credentials and network access")
    except Exception as exc:
        logger.warning("Connection test error: %s", exc)
        return ConnectionTestResponse(success=False, message=str(exc))
    finally:
        if extractor is not None:
            try:
                extractor.close()
            except Exception:
                pass


async def list_source_tables(db: Session, connection_id: str) -> list[dict]:
    """
    Connect to the source DB and return all tables + views as lightweight entries.
    Does NOT extract schema — just lists names.
    """
    from app.domain.connection.crud import get_connection
    connection = get_connection(db, connection_id)
    if connection is None:
        raise ValueError(f"Connection {connection_id} not found")

    config = _build_config(connection)

    def _fetch():
        ext = get_extractor(config)
        try:
            tables = ext.get_tables()   # list of (table_name, schema_name)
            views = ext.get_views()     # list of (view_name, schema_name)
            return tables, views
        finally:
            ext.close()

    tables, views = await asyncio.to_thread(_fetch)

    entries = []
    for table_name, schema_name in tables:
        full_name = f"{schema_name}.{table_name}" if schema_name else table_name
        entries.append({
            "table_name": table_name,
            "schema_name": schema_name,
            "full_name": full_name,
            "object_type": "table",
        })
    for view_name, schema_name in views:
        full_name = f"{schema_name}.{view_name}" if schema_name else view_name
        entries.append({
            "table_name": view_name,
            "schema_name": schema_name,
            "full_name": full_name,
            "object_type": "view",
        })
    return entries


async def extract_selected_tables_background(
    connection_id: str,
    workspace_id: str,
    selected_full_names: list[str],
) -> None:
    """
    Background task: extract schema for selected tables/views one at a time.
    Updates processing_progress after each table so the status endpoint shows live progress.

    IMPORTANT: opens its own DB session rather than reusing the request-scoped one.
    FastAPI/Starlette tears down `Depends(get_db)` sessions as soon as the response
    is sent, which happens BEFORE queued BackgroundTasks run — reusing that session
    here caused writes (including the final "ready"/"error" status update) to
    silently fail on a closed session, leaving `processing_status` stuck forever.
    """
    from app.db.session import SessionLocal
    from app.domain.connection import crud

    db = SessionLocal()
    try:
        connection = crud.get_connection(db, connection_id)
        if connection is None:
            return

        total = len(selected_full_names)
        crud.update_processing_status(db, connection_id, "extracting", progress=0, total=total)

        config = _build_config(connection)
        extracted: list[TableInfo] = []
        for i, full_name in enumerate(selected_full_names):
            # Parse schema + table from full_name
            if "." in full_name:
                schema_name, table_name = full_name.split(".", 1)
            else:
                schema_name, table_name = None, full_name

            def _extract_one(tn=table_name, sn=schema_name, fn=full_name):
                ext = get_extractor(config)
                try:
                    # Determine object type
                    views = {v for v, _ in ext.get_views()} if hasattr(ext, "get_views") else set()
                    is_view = tn in views

                    table_info = ext.get_table_info(tn, sn)

                    # Attach sample values per column
                    if is_view:
                        # per-column DISTINCT re-evaluates the whole view each time
                        samples = ext.get_sample_values_bulk(tn, [c.name for c in table_info.columns], sn)
                        for col in table_info.columns:
                            col.sample_values = samples.get(col.name, [])
                    else:
                        for col in table_info.columns:
                            try:
                                col.sample_values = ext.get_sample_values(tn, col.name, sn)
                            except Exception:
                                col.sample_values = []

                    # Build a proper TableInfo
                    result = TableInfo(
                        table_name=tn,
                        schema_name=sn,
                        full_name=fn,
                        object_type="view" if is_view else "table",
                        row_count=table_info.row_count,
                        columns=table_info.columns,
                        primary_keys=[c.name for c in table_info.columns if c.is_primary_key],
                        foreign_keys=table_info.foreign_keys,
                        view_definition=ext.get_view_definition(tn, sn) if is_view else None,
                        source_connection_id=connection_id,
                        is_active=True,
                    )
                    return result
                finally:
                    ext.close()

            try:
                table_info = await asyncio.to_thread(_extract_one)
                extracted.append(table_info)
                table_info.source_connection_id = connection_id
                crud.upsert_db_table(db, connection_id, workspace_id, table_info)
            except Exception as exc:
                logger.error("Failed extracting %s: %s", full_name, exc)

            crud.update_processing_status(db, connection_id, "extracting", progress=i + 1, total=total)

        crud.update_processing_status(db, connection_id, "ready", progress=total, total=total)
        logger.info("Extraction complete for connection %s: %d tables", connection_id, len(extracted))

    except Exception as exc:
        logger.error("Extraction background task failed for %s: %s", connection_id, exc)
        try:
            crud.update_processing_status(db, connection_id, "error", error=str(exc))
        except Exception:
            logger.error("Extraction background task: also failed to persist error status for %s", connection_id)
    finally:
        db.close()


async def run_enrichment_background(
    connection_id: str,
    workspace_id: str,
    table_names: Optional[list[str]] = None,
) -> None:
    """
    Background task: LLM enrichment of stored tables.
    Runs process_tables_in_batches() then infer_relationships_with_llm().

    Opens its own DB session — see extract_selected_tables_background's docstring
    for why the request-scoped session must not be reused here.
    """
    from app.db.session import SessionLocal
    from app.domain.connection import crud
    from app.llm.orchestrator import build_llm, process_tables_in_batches, infer_relationships_with_llm

    db = SessionLocal()
    try:
        rows = crud.list_db_tables(db, connection_id, workspace_id)
        tables = [crud.deserialize_db_table(r) for r in rows]

        if table_names:
            tables = [t for t in tables if t.table_name in table_names or t.full_name in table_names]

        total = len(tables)
        if total == 0:
            crud.update_processing_status(db, connection_id, "done", progress=0, total=0)
            return

        crud.update_processing_status(db, connection_id, "processing", progress=0, total=total)

        llm = build_llm()
        processed_count = 0

        def _progress_cb(done: int, _total: int):
            nonlocal processed_count
            processed_count = done
            crud.update_processing_status(db, connection_id, "processing", progress=done, total=total)

        enriched = await process_tables_in_batches(tables, llm, progress_callback=_progress_cb)

        # Infer cross-table relationships
        inferred_rels = await infer_relationships_with_llm(enriched, llm)

        # Merge inferred relationships back into tables and persist
        rel_map: dict[str, list] = {}
        for rel in inferred_rels:
            rel_map.setdefault(rel.from_table, []).append(rel)

        for table in enriched:
            if table.full_name in rel_map:
                table.inferred_relationships = rel_map[table.full_name]
            crud.upsert_db_table(db, connection_id, workspace_id, table)

        # Sync enriched table descriptions to Azure AI Search (non-fatal)
        try:
            from app.search.client import azure_search_client # type: ignore
            azure_search_client.index_table_descriptions(workspace_id, enriched)
        except Exception as e:
            logger.warning(f"Azure Search table indexing failed (non-fatal): {e}")

        crud.update_processing_status(db, connection_id, "done", progress=total, total=total)
        logger.info("Enrichment complete for connection %s", connection_id)

    except Exception as exc:
        logger.error("Enrichment background task failed for %s: %s", connection_id, exc)
        try:
            crud.update_processing_status(db, connection_id, "error", error=str(exc))
        except Exception:
            logger.error("Enrichment background task: also failed to persist error status for %s", connection_id)
    finally:
        db.close()
