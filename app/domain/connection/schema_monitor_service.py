"""
Schema Monitor Service
Ports the schema change detection and suggestion logic from the old codebase.
session_id → workspace_id throughout.
"""
import asyncio
import concurrent.futures
import logging
import re
import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy.orm import Session

from app.domain.connection.types import ChangeSuggestion, ConnectionConfig, SchemaChange
from app.extractors.change_detector import SchemaChangeDetector
from app.extractors.db_extractor import get_extractor

logger = logging.getLogger(__name__)

_executor = concurrent.futures.ThreadPoolExecutor(max_workers=4)


def _run_sync(fn, *args):
    loop = asyncio.get_event_loop()
    return loop.run_in_executor(_executor, fn, *args)


# ── Helpers ────────────────────────────────────────────────────────────────────

def _load_stored_tables(db: Session, workspace_id: str):
    """Load all stored TableInfo objects for a workspace."""
    from app.domain.connection import crud
    from app.db.models.connection import DbTable
    rows = db.query(DbTable).filter(DbTable.workspace_id == workspace_id).all()
    return [crud.deserialize_db_table(r) for r in rows]


async def list_checkable_tables(db: Session, workspace_id: str, connection_id: str) -> list[dict]:
    """
    Merged picker source for 'select tables to check' — every stored
    (cataloged) table plus every live table/view the connection currently
    has, each tagged is_cataloged. Reuses the same cheap name-only listing
    connection/service.py's list_source_tables already does for the initial
    extract flow — no full get_table_info() here, just names.
    """
    from app.domain.connection import service as conn_service

    stored = _load_stored_tables(db, workspace_id)
    stored_names = {t.full_name for t in stored}

    live_entries = await conn_service.list_source_tables(db, connection_id)

    by_full_name: dict[str, dict] = {}
    for t in stored:
        by_full_name[t.full_name] = {
            "full_name": t.full_name, "table_name": t.table_name,
            "schema_name": t.schema_name, "object_type": t.object_type,
            "is_cataloged": True,
        }
    for entry in live_entries:
        existing = by_full_name.get(entry["full_name"])
        if existing:
            continue  # already covered by the stored-table pass above
        by_full_name[entry["full_name"]] = {**entry, "is_cataloged": False}

    return sorted(by_full_name.values(), key=lambda e: e["full_name"])


def _extract_selected_tables_sync(config: ConnectionConfig, selected_tables: list[str], object_types: dict[str, str]):
    """
    Re-extract only the selected tables/views from the live DB — replaces the
    old unconditional 'extract everything' pass so a check can be scoped to
    what the user actually picked (see checkable-tables/CheckForChangesRequest).
    Runs in thread pool. A selected name that no longer exists live is simply
    omitted from the result (not raised) — SchemaChangeDetector.detect_changes
    then naturally reports it as dropped_table/dropped_view, since it'll be
    present in stored_tables but missing here.

    object_types: {full_name: "table"|"view"} — from list_checkable_tables's
    live listing, so we know whether to call get_view_definition() without a
    second live round-trip per table.
    """
    extractor = get_extractor(config)
    live_tables = []
    try:
        for full_name in selected_tables:
            if "." in full_name:
                schema, table_name = full_name.split(".", 1)
            else:
                schema, table_name = None, full_name
            is_view = object_types.get(full_name) == "view"
            try:
                table_info = extractor.get_table_info(table_name, schema)
            except Exception as e:
                logger.info(f"'{full_name}' no longer exists live (or failed to extract) — "
                            f"treating as dropped if it's a stored table: {e}")
                continue
            table_info.object_type = "view" if is_view else "table"
            table_info.schema_name = schema
            table_info.full_name = full_name
            if is_view:
                try:
                    table_info.view_definition = extractor.get_view_definition(table_name, schema)
                except Exception:
                    pass
            live_tables.append(table_info)
    finally:
        extractor.close()
    return live_tables


# ── generate_suggestions ───────────────────────────────────────────────────────

def generate_suggestions(workspace_id: str, changes: list, db: Session) -> list:
    """
    For each detected SchemaChange, generate ontology-layer ChangeSuggestion
    records — flags for a human to review content (business rules, tribal
    knowledge, terms, examples) that may reference something this change
    affected. Table-layer description updates (column/table description) are
    NOT generated here anymore — those are safe, well-formed rewrites derived
    purely from the change's own data, so apply_change (schema_monitor_service.py)
    applies them directly as part of accepting the change itself. This function
    is now only ever called with a single already-accepted change (see
    accept_change in schema_monitor_router.py), but still takes a list for
    backward compatibility with that call shape.

    Several of these ontology-layer suggestions are literally "[REVIEW] ..."
    placeholders, not a proposed final value — never auto-apply suggested_value
    verbatim; a human approves (optionally editing reviewed_value) via
    PUT .../suggestions/{id}/approve.
    """
    suggestions = []
    now = datetime.utcnow().isoformat()

    def _word_replace(text: str, old: str, new: str) -> str:
        return re.sub(rf"\b{re.escape(old)}\b", new, text, flags=re.IGNORECASE)

    for change in changes:
        change_id = change.change_id
        change_type = change.change_type
        table_name = change.table_name
        col_name = change.column_name

        # new_table / new_column / new_view / new_relationship / dropped_relationship
        # are purely additive/structural — nothing existed before for ontology
        # content to have referenced, so there's nothing to flag for review.
        if change_type in ("new_table", "new_column", "new_view", "new_relationship", "dropped_relationship"):
            continue

        # ── ONTOLOGY-LAYER suggestions ───────────────────────────────────────
        affected_table = table_name
        affected_col = col_name
        rename_target = change.rename_candidate if change_type == "probable_rename" else None

        # Terms
        try:
            from app.domain.ontology import crud as ontology_crud
            for term in ontology_crud.list_terms(db, workspace_id):
                affected = False
                cur = sug = ""
                for mapping in term.table_mappings:
                    m_table = f"{mapping.schema_name}.{mapping.table_name}" if mapping.schema_name else mapping.table_name
                    col_match = (mapping.column_name or "").lower() == (affected_col or "").lower()
                    table_match = m_table.lower() == affected_table.lower()
                    if table_match and (affected_col is None or col_match):
                        affected = True
                        if change_type == "probable_rename" and rename_target:
                            cur = f"{m_table}.{mapping.column_name}"
                            sug = f"{m_table}.{rename_target}"
                        elif change_type in ("dropped_table", "dropped_view"):
                            cur = m_table
                            sug = f"[REVIEW] {m_table} has been dropped — update or remove this mapping"
                        elif change_type == "dropped_column":
                            cur = f"{m_table}.{mapping.column_name}"
                            sug = f"[REVIEW] {m_table}.{mapping.column_name} has been dropped — update or remove this mapping"
                        else:
                            cur = f"{m_table}.{mapping.column_name or ''}"
                            sug = f"[REVIEW] {change.description}"
                        break
                if affected:
                    suggestions.append(ChangeSuggestion(
                        suggestion_id=str(uuid.uuid4()),
                        change_id=change_id,
                        layer="ontology",
                        entity_type="term_mapping",
                        entity_id=term.id,
                        entity_name=f"Term: {term.term}",
                        description=f"KPI/Term '{term.term}' has a table mapping affected by this change",
                        current_value=cur,
                        suggested_value=sug,
                        created_at=now,
                    ))
        except Exception as e:
            logger.warning(f"generate_suggestions: error scanning terms: {e}")

        # Examples
        try:
            from app.domain.ontology import crud as ontology_crud
            for ex in ontology_crud.list_examples(db, workspace_id):
                sql_lower = (ex.sql or "").lower()
                tbl_lower = affected_table.lower().split(".")[-1]
                if tbl_lower in sql_lower or (affected_col and affected_col.lower() in sql_lower):
                    if change_type == "probable_rename" and rename_target and affected_col:
                        suggested_sql = _word_replace(ex.sql, affected_col, rename_target)
                    else:
                        suggested_sql = f"[REVIEW] SQL may reference a changed/dropped object: {change.description}\n\n{ex.sql}"
                    suggestions.append(ChangeSuggestion(
                        suggestion_id=str(uuid.uuid4()),
                        change_id=change_id,
                        layer="ontology",
                        entity_type="example_sql",
                        entity_id=ex.id,
                        entity_name=f"Example: {ex.natural_language[:60]}",
                        description="Query example SQL may reference an affected column/table",
                        current_value=ex.sql,
                        suggested_value=suggested_sql,
                        created_at=now,
                    ))
        except Exception as e:
            logger.warning(f"generate_suggestions: error scanning examples: {e}")

        # Rules
        try:
            from app.domain.ontology import crud as ontology_crud
            for rule in ontology_crud.list_rules(db, workspace_id):
                applies_lower = [a.lower() for a in (rule.applies_to or [])]
                if affected_table.lower() in applies_lower or affected_table.lower().split(".")[-1] in applies_lower:
                    suggestions.append(ChangeSuggestion(
                        suggestion_id=str(uuid.uuid4()),
                        change_id=change_id,
                        layer="ontology",
                        entity_type="rule_applies",
                        entity_id=rule.id,
                        entity_name=f"Rule: {rule.rule[:60]}",
                        description=f"Business rule applies to '{affected_table}' which was affected by this change",
                        current_value=", ".join(rule.applies_to or []),
                        suggested_value=f"[REVIEW] Table '{affected_table}' changed — verify rule still applies: {rule.rule[:120]}",
                        created_at=now,
                    ))
        except Exception as e:
            logger.warning(f"generate_suggestions: error scanning rules: {e}")

        # Tribal knowledge
        try:
            from app.domain.ontology import crud as ontology_crud
            for tk in ontology_crud.list_tribal(db, workspace_id):
                combined = ((tk.title or "") + " " + (tk.content or "")).lower()
                col_hit = affected_col and affected_col.lower() in combined
                tbl_hit = affected_table.lower().split(".")[-1] in combined
                applies_lower = [a.lower() for a in (tk.applies_to or [])]
                applies_hit = affected_table.lower() in applies_lower
                if col_hit or tbl_hit or applies_hit:
                    if change_type == "probable_rename" and rename_target and affected_col:
                        sug_content = _word_replace(tk.content, affected_col, rename_target)
                    else:
                        sug_content = f"[REVIEW] Content may reference an affected object ({change.description}):\n\n{tk.content}"
                    suggestions.append(ChangeSuggestion(
                        suggestion_id=str(uuid.uuid4()),
                        change_id=change_id,
                        layer="ontology",
                        entity_type="tribal_content",
                        entity_id=tk.id,
                        entity_name=f"Tribal: {tk.title[:60]}",
                        description="Tribal knowledge entry may reference an affected column/table",
                        current_value=tk.content,
                        suggested_value=sug_content,
                        created_at=now,
                    ))
        except Exception as e:
            logger.warning(f"generate_suggestions: error scanning tribal: {e}")

    return suggestions


# ── detect_changes_background ──────────────────────────────────────────────────

async def detect_changes_background(
    workspace_id: str,
    connection_id: str,
    selected_tables: list[str],
) -> None:
    """
    Background task: re-extract ONLY the selected tables/views from the live
    schema and diff them against their stored counterparts. Scoped to
    `selected_tables` (from GET .../monitor/checkable-tables) rather than the
    whole connection — the old unconditional "check everything" behavior is
    what this replaces. Suggestion generation no longer happens here — it now
    happens per-change at accept-time (see apply_change/accept_change), so
    it's never computed for a change the user ends up dismissing.

    Opens its own DB session — reusing a request-scoped `Depends(get_db)` session
    here breaks once the request/response cycle tears it down, which happens
    before queued BackgroundTasks run. See extract_selected_tables_background for
    the full explanation of this class of bug.
    """
    from app.db.session import SessionLocal
    from app.domain.connection import crud, service as conn_service
    from app.domain.connection.schema_crud import (
        create_baseline_snapshot, get_snapshot, upsert_snapshot
    )

    db = SessionLocal()
    try:
        connection = crud.get_connection(db, connection_id)
        if connection is None:
            logger.error(f"detect_changes_background: connection {connection_id} not found")
            return

        # Build ConnectionConfig from the saved connection row
        from app.domain.connection.service import _build_config
        config = _build_config(connection)

        stored_tables = [t for t in _load_stored_tables(db, workspace_id) if t.full_name in selected_tables]

        live_entries = await conn_service.list_source_tables(db, connection_id)
        object_types = {e["full_name"]: e["object_type"] for e in live_entries}
        live_tables = await asyncio.to_thread(_extract_selected_tables_sync, config, selected_tables, object_types)

        detector = SchemaChangeDetector()
        changes = detector.detect_changes(stored_tables, live_tables)

        snapshot = get_snapshot(db, workspace_id)
        if not snapshot:
            snapshot = create_baseline_snapshot(db, workspace_id)

        snapshot.last_checked_at = datetime.utcnow().isoformat()
        snapshot.pending_changes.extend(changes)
        snapshot.check_in_progress = False

        upsert_snapshot(db, workspace_id, snapshot)
        logger.info(f"Schema check completed for {workspace_id}: {len(changes)} changes detected "
                    f"across {len(selected_tables)} selected table(s)")

    except Exception as e:
        logger.error(f"Schema check failed for {workspace_id}: {e}", exc_info=True)
        try:
            snapshot = get_snapshot(db, workspace_id)
            if snapshot:
                snapshot.check_in_progress = False
                upsert_snapshot(db, workspace_id, snapshot)
        except Exception:
            logger.error(f"detect_changes_background: also failed to clear check_in_progress for {workspace_id}")
    finally:
        db.close()


# ── apply_change ───────────────────────────────────────────────────────────────

def _reextract_one_table_sync(
    config: ConnectionConfig, full_name: str, connection_id: str,
    sample_values_for: Optional[set] = None,
):
    """Live re-extraction of a single table/view, for accept-time apply
    branches that need current physical facts (a new column's real type/
    nullability, a constraint's current value, the current FK list) that
    the SchemaChange record itself doesn't carry in structured form. Returns
    None (doesn't raise) if the table can't be extracted — callers treat that
    as 'nothing to apply' rather than failing the whole accept.

    get_table_info() alone doesn't populate sample_values — that's a
    separate get_sample_values() call per column (same extra step
    apply_change's pre-existing _extract_new_table, just above, already
    does for a brand-new table's entire column set). Only fetch it for the
    column name(s) actually passed in `sample_values_for` — accepting a
    single new_column only needs it for that one new column, and
    constraint_changed/new_relationship/dropped_relationship don't need it
    at all (don't fetch it for every column in the table on every accept)."""
    if "." in full_name:
        schema, table_name = full_name.split(".", 1)
    else:
        schema, table_name = None, full_name
    extractor = get_extractor(config)
    try:
        table_info = extractor.get_table_info(table_name, schema)
        table_info.schema_name = schema
        table_info.full_name = full_name
        table_info.source_connection_id = connection_id
        if sample_values_for:
            wanted = {c.lower() for c in sample_values_for}
            for col in table_info.columns:
                if col.name.lower() in wanted:
                    try:
                        col.sample_values = extractor.get_sample_values(table_name, col.name, schema, limit=5)
                    except Exception:
                        col.sample_values = []
        return table_info
    except Exception as e:
        logger.error(f"_reextract_one_table_sync: failed to re-extract '{full_name}': {e}")
        return None
    finally:
        extractor.close()


_background_tasks: set = set()  # strong refs so fire-and-forget tasks aren't GC'd mid-run


def _sample_view_sync(config: ConnectionConfig, full_name: str, column_names: list[str]) -> dict:
    schema, table_name = full_name.split(".", 1) if "." in full_name else (None, full_name)
    extractor = get_extractor(config)
    try:
        return extractor.get_sample_values_bulk(table_name, column_names, schema, limit=5)
    finally:
        extractor.close()


async def _fill_view_samples_background(config: ConnectionConfig, workspace_id: str,
                                        connection_id: str, full_name: str):
    """Fill sample_values on a just-accepted view after the accept request has
    already returned. Uses its own DB session (the request's is closed by then)."""
    from app.db.session import SessionLocal
    from app.domain.connection import crud
    try:
        s = SessionLocal()
        try:
            row = next((r for r in crud.list_db_tables(s, connection_id, workspace_id)
                        if crud.deserialize_db_table(r).full_name.lower() == full_name.lower()), None)
            if row is None:
                return
            table = crud.deserialize_db_table(row)
            samples = await asyncio.to_thread(
                _sample_view_sync, config, full_name, [c.name for c in table.columns])
            # re-read: the user may have edited the table while we were sampling
            s.expire_all()
            row = next((r for r in crud.list_db_tables(s, connection_id, workspace_id)
                        if crud.deserialize_db_table(r).full_name.lower() == full_name.lower()), None)
            if row is None:
                return
            table = crud.deserialize_db_table(row)
            for col in table.columns:
                col.sample_values = samples.get(col.name, [])
            crud.upsert_db_table(s, connection_id, workspace_id, table)
        finally:
            s.close()
    except Exception as e:
        logger.warning(f"background sample fill failed for view '{full_name}': {e}")


async def apply_change(workspace_id: str, connection_id: str, change_id: str, db: Session):
    """Accept a schema change and update stored tables accordingly."""
    from app.domain.connection import crud
    from app.domain.connection.schema_crud import get_snapshot

    snapshot = get_snapshot(db, workspace_id)
    if not snapshot:
        return None

    change = next((c for c in snapshot.pending_changes if c.change_id == change_id), None)
    if not change:
        return None

    if change.change_type in ("new_table", "new_view"):
        connection = crud.get_connection(db, connection_id)
        if connection:
            from app.domain.connection.service import _build_config
            config = _build_config(connection)

            def _extract_new_table():
                if "." in change.table_name:
                    schema, table_name = change.table_name.split(".", 1)
                else:
                    schema, table_name = None, change.table_name
                extractor = get_extractor(config)
                is_view = change.change_type == "new_view"
                try:
                    # Views can be very expensive to evaluate (COUNT(*) / sampling
                    # on a complex view took 35-50s each), so for a view accept only
                    # does the metadata here; sample values are filled in afterwards
                    # by _fill_view_samples_background.
                    extractor.skip_row_count = is_view
                    table_info = extractor.get_table_info(table_name, schema)
                    table_info.object_type = "view" if is_view else "table"
                    table_info.schema_name = schema
                    table_info.full_name = change.table_name
                    if is_view:
                        table_info.view_definition = extractor.get_view_definition(table_name, schema)
                    else:
                        for col in table_info.columns:
                            try:
                                col.sample_values = extractor.get_sample_values(table_name, col.name, schema, limit=5)
                            except Exception:
                                col.sample_values = []
                    table_info.source_connection_id = connection_id
                    table_info.llm_processed = False
                    return table_info
                finally:
                    extractor.close()

            try:
                new_table = await asyncio.to_thread(_extract_new_table)
                # Use workspace_id as a proxy since DbTable.workspace_id stores workspace_id
                crud.upsert_db_table(db, connection_id, workspace_id, new_table)
                if change.change_type == "new_view":
                    task = asyncio.create_task(_fill_view_samples_background(
                        config, workspace_id, connection_id, change.table_name))
                    _background_tasks.add(task)
                    task.add_done_callback(_background_tasks.discard)
            except Exception as e:
                # The session may be mid-failed-transaction (e.g. a failed upsert);
                # roll back so the caller's next commit doesn't blow up with
                # PendingRollbackError and turn this into a 500.
                db.rollback()
                logger.error(f"Failed to extract new table {change.table_name}: {e}")

    elif change.change_type == "dropped_column":
        rows = crud.list_db_tables(db, connection_id, workspace_id)
        for row in rows:
            table = crud.deserialize_db_table(row)
            if table.full_name.lower() == change.table_name.lower():
                for col in table.columns:
                    if col.name.lower() == (change.column_name or "").lower():
                        col.description = f"[DEPRECATED] {col.description or ''}"
                        # Unconditional, even for a former primary key — unlike
                        # PATCH /schema/tables/{name}'s guard (which protects a
                        # still-live PK), this column is confirmed gone from the
                        # live DB, so leaving it active is the actual hazard.
                        col.is_active = False
                        break
                crud.upsert_db_table(db, connection_id, workspace_id, table)
                break

    elif change.change_type == "new_column":
        connection = crud.get_connection(db, connection_id)
        if connection:
            from app.domain.connection.service import _build_config
            config = _build_config(connection)
            fresh = await asyncio.to_thread(
                _reextract_one_table_sync, config, change.table_name, connection_id,
                {change.column_name} if change.column_name else None,
            )
            if fresh:
                new_col = next((c for c in fresh.columns if c.name.lower() == (change.column_name or "").lower()), None)
                if new_col:
                    rows = crud.list_db_tables(db, connection_id, workspace_id)
                    for row in rows:
                        table = crud.deserialize_db_table(row)
                        if table.full_name.lower() == change.table_name.lower():
                            if not any(c.name.lower() == new_col.name.lower() for c in table.columns):
                                table.columns.append(new_col)
                            crud.upsert_db_table(db, connection_id, workspace_id, table)
                            break

    elif change.change_type == "constraint_changed":
        connection = crud.get_connection(db, connection_id)
        if connection:
            from app.domain.connection.service import _build_config
            config = _build_config(connection)
            fresh = await asyncio.to_thread(_reextract_one_table_sync, config, change.table_name, connection_id)
            if fresh:
                fresh_col = next((c for c in fresh.columns if c.name.lower() == (change.column_name or "").lower()), None)
                if fresh_col:
                    rows = crud.list_db_tables(db, connection_id, workspace_id)
                    for row in rows:
                        table = crud.deserialize_db_table(row)
                        if table.full_name.lower() == change.table_name.lower():
                            for col in table.columns:
                                if col.name.lower() == fresh_col.name.lower():
                                    # Copy all three rather than parse which one
                                    # changed from free-text old/new_value — simpler,
                                    # robust to any combination, idempotent either way.
                                    col.is_nullable = fresh_col.is_nullable
                                    col.is_primary_key = fresh_col.is_primary_key
                                    col.is_foreign_key = fresh_col.is_foreign_key
                                    break
                            crud.upsert_db_table(db, connection_id, workspace_id, table)
                            break

    elif change.change_type in ("new_relationship", "dropped_relationship"):
        connection = crud.get_connection(db, connection_id)
        if connection:
            from app.domain.connection.service import _build_config
            config = _build_config(connection)
            fresh = await asyncio.to_thread(_reextract_one_table_sync, config, change.table_name, connection_id)
            if fresh:
                rows = crud.list_db_tables(db, connection_id, workspace_id)
                for row in rows:
                    table = crud.deserialize_db_table(row)
                    if table.full_name.lower() == change.table_name.lower():
                        # foreign_keys is purely DB-introspected/physical — never
                        # user-edited (only inferred_relationships is curated, via
                        # POST/PUT/DELETE .../relationships) — safe to replace
                        # wholesale from the fresh live extraction. Leaves
                        # inferred_relationships completely untouched.
                        table.foreign_keys = fresh.foreign_keys
                        crud.upsert_db_table(db, connection_id, workspace_id, table)
                        break

    elif change.change_type == "probable_rename":
        rows = crud.list_db_tables(db, connection_id, workspace_id)
        for row in rows:
            table = crud.deserialize_db_table(row)
            if table.full_name.lower() == change.table_name.lower():
                for col in table.columns:
                    if col.name.lower() == (change.column_name or "").lower():
                        old_name = col.name
                        col.name = change.rename_candidate
                        col.description = f"{col.description or ''} (Renamed from {old_name})".strip()
                        break
                crud.upsert_db_table(db, connection_id, workspace_id, table)
                break

    elif change.change_type == "type_changed":
        rows = crud.list_db_tables(db, connection_id, workspace_id)
        for row in rows:
            table = crud.deserialize_db_table(row)
            if table.full_name.lower() == change.table_name.lower():
                for col in table.columns:
                    if col.name.lower() == (change.column_name or "").lower():
                        col.data_type = change.new_value
                        col.description = f"{col.description or ''} (Type changed from {change.old_value})".strip()
                        break
                crud.upsert_db_table(db, connection_id, workspace_id, table)
                break

    elif change.change_type in ("dropped_table", "dropped_view"):
        rows = crud.list_db_tables(db, connection_id, workspace_id)
        for row in rows:
            table = crud.deserialize_db_table(row)
            if table.full_name.lower() == change.table_name.lower():
                table.description = f"[DEPRECATED] {table.description or ''}"
                table.is_active = False
                crud.upsert_db_table(db, connection_id, workspace_id, table)
                break

    return snapshot


# ── approve_suggestion ─────────────────────────────────────────────────────────

async def approve_suggestion(workspace_id: str, suggestion_id: str, reviewed_value: str, db: Session):
    """Approve a suggestion — apply the change then move to history."""
    from app.domain.connection import crud
    from app.domain.connection.schema_crud import get_snapshot, upsert_snapshot

    snapshot = get_snapshot(db, workspace_id)
    if not snapshot:
        return None, "Snapshot not found"

    sugg = None
    sugg_idx = -1
    for i, s in enumerate(snapshot.pending_suggestions):
        if s.suggestion_id == suggestion_id:
            sugg = s
            sugg_idx = i
            break

    if sugg is None:
        return None, "Suggestion not found"

    # No more depends_on gate: table-layer description updates now apply
    # directly as part of accepting the change itself (see apply_change) —
    # by the time any suggestion exists to approve here, its change is
    # already resolved. (A "table"-layer entity_type can still show up from
    # a snapshot generated before this change shipped; still handled below
    # for compatibility, just no longer gated on anything.)

    # Apply change based on entity_type
    if sugg.entity_type == "column_description":
        parts = sugg.entity_id.rsplit(".", 1)
        col_name = parts[-1]
        tbl_id = parts[0] if len(parts) == 2 else sugg.entity_id
        # Find the connection for this workspace to get connection_id
        rows_all = (
            db.query(__import__("app.db.models.connection", fromlist=["DbTable"]).DbTable)
            .filter_by(workspace_id=workspace_id)
            .all()
        )
        for row in rows_all:
            table = crud.deserialize_db_table(row)
            if table.full_name.lower() == tbl_id.lower():
                for col in table.columns:
                    if col.name.lower() == col_name.lower():
                        col.description = reviewed_value
                        break
                crud.upsert_db_table(db, row.connection_id, workspace_id, table)
                # Azure Search (non-fatal)
                try:
                    from app.search.client import azure_search_client
                    azure_search_client.index_table_descriptions(workspace_id, [table])
                except Exception as e:
                    logger.warning(f"Azure Search sync failed after column_description approval: {e}")
                break

    elif sugg.entity_type == "table_description":
        rows_all = (
            db.query(__import__("app.db.models.connection", fromlist=["DbTable"]).DbTable)
            .filter_by(workspace_id=workspace_id)
            .all()
        )
        for row in rows_all:
            table = crud.deserialize_db_table(row)
            if table.full_name.lower() == sugg.entity_id.lower():
                table.description = reviewed_value
                crud.upsert_db_table(db, row.connection_id, workspace_id, table)
                try:
                    from app.search.client import azure_search_client
                    azure_search_client.index_table_descriptions(workspace_id, [table])
                except Exception as e:
                    logger.warning(f"Azure Search sync failed after table_description approval: {e}")
                break

    elif sugg.entity_type == "term_mapping":
        try:
            from app.domain.ontology import crud as ontology_crud
            from app.domain.ontology.schemas import OntologyTermUpdate
            term = ontology_crud.get_term(db, workspace_id, sugg.entity_id)
            if term:
                new_notes = (term.notes or "") + f"\n[Schema change] {sugg.description}: {reviewed_value}"
                term = ontology_crud.update_term(db, workspace_id, sugg.entity_id, OntologyTermUpdate(notes=new_notes))
                try:
                    from app.search.client import azure_search_client
                    azure_search_client.upsert_term(workspace_id, term)
                except Exception as e:
                    logger.warning(f"Azure Search sync failed after term_mapping approval: {e}")
        except Exception as e:
            logger.warning(f"approve_suggestion: term_mapping error: {e}")

    elif sugg.entity_type == "example_sql":
        try:
            from app.domain.ontology import crud as ontology_crud
            from app.domain.ontology.schemas import QueryExampleUpdate
            ex = ontology_crud.get_example(db, workspace_id, sugg.entity_id)
            if ex:
                ex = ontology_crud.update_example(db, workspace_id, sugg.entity_id, QueryExampleUpdate(sql=reviewed_value))
                try:
                    from app.search.client import azure_search_client
                    azure_search_client.upsert_example(workspace_id, ex)
                except Exception as e:
                    logger.warning(f"Azure Search sync failed after example_sql approval: {e}")
        except Exception as e:
            logger.warning(f"approve_suggestion: example_sql error: {e}")

    elif sugg.entity_type == "rule_applies":
        try:
            from app.domain.ontology import crud as ontology_crud
            from app.domain.ontology.schemas import BusinessRuleUpdate
            rule = ontology_crud.get_rule(db, workspace_id, sugg.entity_id)
            if rule:
                new_text = rule.rule + f"\n[Schema change note] {reviewed_value}"
                rule = ontology_crud.update_rule(db, workspace_id, sugg.entity_id, BusinessRuleUpdate(rule=new_text))
                try:
                    from app.search.client import azure_search_client
                    azure_search_client.upsert_rule(workspace_id, rule)
                except Exception as e:
                    logger.warning(f"Azure Search sync failed after rule_applies approval: {e}")
        except Exception as e:
            logger.warning(f"approve_suggestion: rule_applies error: {e}")

    elif sugg.entity_type == "tribal_content":
        try:
            from app.domain.ontology import crud as ontology_crud
            from app.domain.ontology.schemas import TribalKnowledgeUpdate
            tk = ontology_crud.get_tribal(db, workspace_id, sugg.entity_id)
            if tk:
                tk = ontology_crud.update_tribal(db, workspace_id, sugg.entity_id, TribalKnowledgeUpdate(content=reviewed_value))
                try:
                    from app.search.client import azure_search_client
                    azure_search_client.upsert_tribal(workspace_id, tk)
                except Exception as e:
                    logger.warning(f"Azure Search sync failed after tribal_content approval: {e}")
        except Exception as e:
            logger.warning(f"approve_suggestion: tribal_content error: {e}")

    sugg.status = "approved"
    sugg.reviewed_value = reviewed_value
    sugg.reviewed_at = datetime.utcnow().isoformat()
    snapshot.pending_suggestions.pop(sugg_idx)
    snapshot.suggestion_history.append(sugg)
    upsert_snapshot(db, workspace_id, snapshot)

    # No suggestion generated going forward ever has depends_on set (see the
    # comment above) — nothing is ever "blocked" anymore, so this is always 0.
    # Kept in the return shape so existing callers/frontend code don't need
    # an API change for this field to just always read 0.
    still_blocked = sum(1 for s in snapshot.pending_suggestions if s.depends_on)
    return sugg, still_blocked


# ── reject_suggestion ──────────────────────────────────────────────────────────

def reject_suggestion(workspace_id: str, suggestion_id: str, db: Session):
    """Reject a suggestion — no changes applied. Moves to history as rejected."""
    from app.domain.connection.schema_crud import get_snapshot, upsert_snapshot

    snapshot = get_snapshot(db, workspace_id)
    if not snapshot:
        return None, "Snapshot not found"

    sugg = None
    sugg_idx = -1
    for i, s in enumerate(snapshot.pending_suggestions):
        if s.suggestion_id == suggestion_id:
            sugg = s
            sugg_idx = i
            break

    if sugg is None:
        return None, "Suggestion not found"

    sugg.status = "rejected"
    sugg.reviewed_at = datetime.utcnow().isoformat()
    snapshot.pending_suggestions.pop(sugg_idx)
    snapshot.suggestion_history.append(sugg)
    upsert_snapshot(db, workspace_id, snapshot)
    return sugg, None
