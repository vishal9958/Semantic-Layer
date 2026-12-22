"""
Workspace promotion: replace a target workspace's semantic-layer content with
a source workspace's current state (dev -> uat -> production pipeline).

Connections are never touched — each environment keeps its own DB connection
(different host/credentials). Everything else that's pure business
definition (ontology terms, query examples, business rules, tribal
knowledge, why-rules, anomaly pipeline/schedule config) is copied
unconditionally. Table-level curation (description/kpi_summary/business_domain/is_active/
grain_level/no_temporal_grain, and per-column description/annotation/
is_active — the exact field set PATCH /schema/tables/{name} accepts, see
app/api/schema_router.py's patch_table), manually-curated relationships, and
searchable dimensions are matched onto the target's own tables/columns by
name and require the target to already have its own connection + extracted
schema — until then those stages are skipped with a warning, not a failure.

The actual copy/re-index work can take minutes on a workspace with a lot of
content, so it runs as a BackgroundTasks job — start_promotion() does the
fast synchronous part (validate, resolve/create the target, mark it
"running") and returns immediately; run_promotion_background() does the slow
part and is polled via GET .../promote/status (see app/api/workspace_router.py
and app/domain/workspace/schemas.py's WorkspacePromoteAck/Status). This
follows the same status-tracking shape as
app/domain/connection/service.py's extract_selected_tables_background, and
shares its most important lesson: the background function MUST open its own
fresh SessionLocal() rather than reuse the request-scoped one, which FastAPI
tears down as soon as the response is sent — before queued BackgroundTasks
run.
"""
import logging
import uuid
from datetime import datetime, timezone

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.api.deps import ensure_workspace_member, ensure_workspace_unlocked, require_can_create_workspace
from app.core.config import settings
from app.db.models.anomaly import AnomalyPipeline, AnomalySchedule
from app.db.models.ontology import (
    BusinessRuleModel,
    OntologyTermModel,
    QueryExampleModel,
    TribalKnowledgeModel,
)
from app.db.models.user import User
from app.db.models.why_rules import WhyRule
from app.db.models.workspace import Workspace
from app.domain.workspace import crud as ws_crud
from app.domain.workspace.schemas import (
    PromotionStageResult,
    PromotionWarning,
    WorkspaceCreate,
    WorkspacePromoteAck,
    WorkspacePromoteRequest,
    WorkspacePromoteResponse,
)

logger = logging.getLogger(__name__)

# Pure-definition tables wiped and fully re-created on every promotion (full
# overwrite/replace semantics). Deliberately NOT the same list as
# ws_crud._cascade_delete_workspace_scoped_rows's delete-on-workspace-delete
# list — that one also includes AnomalyDetection/AnomalySessionSummary/
# SchemaSnapshot, which are pure runtime/target-owned and must never be
# touched by a promotion. SearchableDimension is also deliberately excluded
# here — see _promote_dimensions, which wipes it only when it can actually
# repopulate it (target has schema), to avoid destroying target state it
# can't replace.
_WIPE_MODELS = (
    OntologyTermModel, QueryExampleModel, BusinessRuleModel, TribalKnowledgeModel,
    WhyRule, AnomalyPipeline, AnomalySchedule,
)

# Ordered progress labels — GET .../promote/status reports (progress, total,
# current_stage) against this list so the frontend can show "3 of 11:
# Copying business rules" instead of a bare, unmoving spinner.
_STAGES = [
    "Preparing target",
    "Copying anomaly pipelines",
    "Copying anomaly schedules",
    "Copying ontology terms",
    "Copying query examples",
    "Copying business rules",
    "Copying tribal knowledge",
    "Copying why-rules",
    "Merging table curation & relationships",
    "Copying searchable dimensions",
    "Finishing up",
]


def start_promotion(
    db: Session, source_workspace_id: str, body: WorkspacePromoteRequest, current_user: User,
) -> WorkspacePromoteAck:
    """The fast, synchronous part of a promotion — resolves/validates the
    target and marks it "running", then returns immediately. The actual copy
    work is queued separately (see app/api/workspace_router.py, which calls
    this then background_tasks.add_task(run_promotion_background, ...))."""
    source = ws_crud.get_workspace(db, source_workspace_id)
    if source is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Source workspace not found")

    target, target_created = _resolve_target(db, source, body, current_user)

    if target.promotion_status == "running":
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"A promotion into this workspace is already in progress "
            f"(started stage: '{target.promotion_current_stage}').",
        )

    # The calendar is a definition like the rules and the KPIs: the promoted workspace tells time the way its source does.
    ws_crud.set_calendar(db, target.id, source.calendar)

    ws_crud.update_promotion_status(
        db, target.id, "running", progress=0, total=len(_STAGES),
        current_stage=_STAGES[0], error="", result_json="",
    )

    return WorkspacePromoteAck(
        source_workspace_id=source.id,
        target_workspace_id=target.id,
        target_created=target_created,
        environment=body.environment,
    )


def run_promotion_background(
    source_workspace_id: str, target_workspace_id: str, environment: str, target_created: bool,
) -> None:
    """Background task: does the actual wipe + copy + re-index work, updating
    promotion_progress/current_stage after each stage so GET .../promote/status
    shows live progress. Opens its own DB session — see this module's
    docstring for why the request-scoped one must not be reused here.

    Deliberately a plain `def`, NOT `async def` — everything in this function
    (SQLAlchemy queries, Azure Search calls) is synchronous/blocking, with no
    real await points. FastAPI's BackgroundTasks awaits an `async def` task
    directly on the single event loop that serves every other request; with
    no `await` inside to yield control, that would block ALL other API
    requests for this task's entire multi-minute duration (confirmed — this
    was a real bug, not a hypothetical one). A plain sync callable instead
    gets dispatched to a thread pool automatically (Starlette's
    run_in_threadpool), keeping the event loop free. If real async I/O is
    ever added here, wrap the blocking parts in `await asyncio.to_thread(...)`
    the way extract_selected_tables_background does — don't just add `async`
    back onto this signature without that."""
    from app.db.session import SessionLocal

    db = SessionLocal()
    try:
        def _advance(i: int) -> None:
            ws_crud.update_promotion_status(
                db, target_workspace_id, "running", progress=i,
                current_stage=_STAGES[i] if i < len(_STAGES) else _STAGES[-1],
            )

        warnings: list[PromotionWarning] = []

        _wipe_promotable_rows(db, target_workspace_id)
        _advance(1)

        pipelines_result, pipeline_id_map = _promote_anomaly_pipelines(
            db, source_workspace_id, target_workspace_id, warnings,
        )
        _advance(2)
        schedules_result = _promote_anomaly_schedules(
            db, source_workspace_id, target_workspace_id, pipeline_id_map, warnings,
        )
        _advance(3)

        from app.domain.ontology import crud as ont_crud
        from app.domain.ontology.schemas import (
            BusinessRuleCreate, OntologyTermCreate, QueryExampleCreate, TribalKnowledgeCreate,
        )
        from app.search.client import azure_search_client

        terms_result = _copy_ontology_stage(
            db, source_workspace_id, target_workspace_id, ont_crud.list_terms, ont_crud.create_term,
            OntologyTermCreate, azure_search_client.upsert_term,
        )
        _advance(4)
        examples_result = _copy_ontology_stage(
            db, source_workspace_id, target_workspace_id, ont_crud.list_examples, ont_crud.create_example,
            QueryExampleCreate, azure_search_client.upsert_example,
        )
        _advance(5)
        rules_result = _copy_ontology_stage(
            db, source_workspace_id, target_workspace_id, ont_crud.list_rules, ont_crud.create_rule,
            BusinessRuleCreate, azure_search_client.upsert_rule,
        )
        _advance(6)
        tribal_result = _copy_ontology_stage(
            db, source_workspace_id, target_workspace_id, ont_crud.list_tribal, ont_crud.create_tribal,
            TribalKnowledgeCreate, azure_search_client.upsert_tribal,
        )
        _advance(7)

        why_rules_result = _promote_why_rules(db, source_workspace_id, target_workspace_id)
        _advance(8)

        from app.domain.connection import crud as conn_crud
        target_rows = conn_crud.list_db_tables_by_workspace(db, target_workspace_id)
        target_by_name = _build_name_index(target_rows)

        curation_result, relationships_result = _promote_table_curation(
            db, source_workspace_id, target_workspace_id, target_by_name, warnings,
        )
        _advance(9)
        dimensions_result = _promote_dimensions(
            db, source_workspace_id, target_workspace_id, target_by_name, warnings,
        )
        _advance(10)

        response = WorkspacePromoteResponse(
            source_workspace_id=source_workspace_id,
            target_workspace_id=target_workspace_id,
            target_created=target_created,
            environment=environment,
            promoted_at=datetime.now(timezone.utc),
            ontology_terms=terms_result,
            query_examples=examples_result,
            business_rules=rules_result,
            tribal_knowledge=tribal_result,
            why_rules=why_rules_result,
            anomaly_pipelines=pipelines_result,
            anomaly_schedules=schedules_result,
            table_curation=curation_result,
            relationships=relationships_result,
            searchable_dimensions=dimensions_result,
            warnings=warnings,
        )
        ws_crud.update_promotion_status(
            db, target_workspace_id, "succeeded", progress=len(_STAGES), total=len(_STAGES),
            current_stage="Done", result_json=response.model_dump_json(),
        )
        logger.info("Promotion complete: %s -> %s (%s)", source_workspace_id, target_workspace_id, environment)
    except Exception as exc:
        logger.error("Promotion background task failed (%s -> %s): %s", source_workspace_id, target_workspace_id, exc)
        try:
            ws_crud.update_promotion_status(db, target_workspace_id, "failed", error=str(exc))
        except Exception:
            logger.error("Promotion background task: also failed to persist error status for %s", target_workspace_id)
    finally:
        db.close()


# ── Target resolution ────────────────────────────────────────────────────────

def _resolve_target(
    db: Session, source: Workspace, body: WorkspacePromoteRequest, current_user: User,
) -> tuple[Workspace, bool]:
    """Returns (target_workspace, target_created)."""
    if body.target_workspace_id:
        if body.target_workspace_id == source.id:
            raise HTTPException(status.HTTP_409_CONFLICT, "A workspace cannot be promoted into itself.")
        target = ws_crud.get_workspace(db, body.target_workspace_id)
        if target is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "target_workspace_id not found.")
        if target.promoted_from_id is not None and target.promoted_from_id != source.id:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "That workspace is already linked as the promotion target of a different source workspace.",
            )
        if target.promoted_from_id is None:
            target = ws_crud.link_promotion_source(db, target.id, source.id, body.environment)
        target_created = False
    else:
        existing = ws_crud.get_promotion_target(db, source.id, body.environment)
        if existing is not None:
            target, target_created = existing, False
        else:
            require_can_create_workspace(current_user)
            new_ws = ws_crud.create_workspace(
                db, current_user.id,
                WorkspaceCreate(
                    name=body.target_name or f"{source.name} ({body.environment})",
                    description=body.target_description or source.description,
                    environment=body.environment,
                ),
            )
            target = ws_crud.link_promotion_source(db, new_ws.id, source.id, body.environment)
            target_created = True

    ensure_workspace_member(db, target.id, current_user.id, min_role="owner")
    ensure_workspace_unlocked(db, target.id)
    return target, target_created


# ── Step 2: wipe target's pure-definition rows ───────────────────────────────

def _wipe_promotable_rows(db: Session, target_id: str) -> None:
    for model in _WIPE_MODELS:
        db.query(model).filter(model.workspace_id == target_id).delete(synchronize_session=False)
    db.commit()
    ws_crud.purge_workspace_search_indexes(target_id)


# ── Steps 3-4: anomaly pipelines + schedules ─────────────────────────────────

def _promote_anomaly_pipelines(
    db: Session, source_id: str, target_id: str, warnings: list[PromotionWarning],
) -> tuple[PromotionStageResult, dict[str, str]]:
    """Re-derives each pipeline from the code registry rather than copying
    stored JSON — more correct than a raw copy (avoids carrying stale
    metadata if the pipeline's code changed since the source's attach-time),
    and there's no PATCH-pipeline endpoint that would let stored JSON diverge
    from code truth anyway. Returns (result, {old_pipeline_id: new_pipeline_id})
    for step 4's schedule remap."""
    result = PromotionStageResult(attempted=False)
    id_map: dict[str, str] = {}
    if not settings.ANOMALY_DETECTION_ENABLED:
        return result, id_map
    result.attempted = True

    from app.domain.anomaly.crud import list_pipelines, upsert_pipeline_from_metadata
    from app.pipelines.registry import pipeline_registry

    for row in list_pipelines(db, source_id):
        meta = pipeline_registry.get(row.pipeline_key)
        if meta is None:
            result.skipped += 1
            warnings.append(PromotionWarning(
                stage="anomaly_pipelines", code="pipeline_not_in_registry",
                message=f"Pipeline '{row.pipeline_key}' no longer exists in the code registry — skipped.",
                source_ref=row.pipeline_key,
            ))
            continue
        new_row = upsert_pipeline_from_metadata(db, target_id, str(uuid.uuid4()), meta)
        id_map[row.id] = new_row.id
        result.created += 1
    return result, id_map


def _promote_anomaly_schedules(
    db: Session, source_id: str, target_id: str, pipeline_id_map: dict[str, str],
    warnings: list[PromotionWarning],
) -> PromotionStageResult:
    result = PromotionStageResult(attempted=False)
    if not settings.ANOMALY_DETECTION_ENABLED:
        return result
    result.attempted = True

    from app.domain.anomaly.crud import list_schedules, schedule_to_schema, create_schedule

    for row in list_schedules(db, source_id):
        sched = schedule_to_schema(row)
        remapped_ids = []
        for old_pid in sched.pipeline_ids:
            new_pid = pipeline_id_map.get(old_pid)
            if new_pid is None:
                warnings.append(PromotionWarning(
                    stage="anomaly_schedules", code="pipeline_not_promoted",
                    message=f"Schedule '{sched.name}' referenced a pipeline that wasn't promoted — "
                            f"dropped from its pipeline list.",
                    source_ref=old_pid,
                ))
                continue
            remapped_ids.append(new_pid)
        # last_run_at/next_run_at/status are execution state, not copied —
        # create_schedule recomputes status fresh from `enabled`.
        create_schedule(
            db, target_id, str(uuid.uuid4()),
            name=sched.name, description=sched.description,
            pipeline_ids=remapped_ids,
            selected_kpis=sched.selected_kpis,
            selected_dimensions=sched.selected_dimensions,
            parameters=sched.parameters,
            frequency=sched.frequency.model_dump(),
            enabled=sched.enabled,
        )
        result.created += 1
    return result


# ── Step 5: ontology terms / examples / rules / tribal knowledge / why-rules ──

_ONTOLOGY_EXCLUDE = {"id", "workspace_id", "created_at", "updated_at"}


def _copy_ontology_stage(db: Session, source_id: str, target_id: str, list_fn, create_fn, create_schema, upsert_fn) -> PromotionStageResult:
    """One content type's worth of the ontology bulk-copy (terms, examples,
    rules, or tribal knowledge) — a standalone function rather than a nested
    closure so run_promotion_background can call each one separately and
    advance the progress/current_stage between them."""
    result = PromotionStageResult(attempted=True)
    for row in list_fn(db, source_id):
        try:
            data = create_schema(**row.model_dump(exclude=_ONTOLOGY_EXCLUDE))
            item = create_fn(db, target_id, data)
            result.created += 1
            try:
                upsert_fn(target_id, item)
            except Exception as e:
                result.errors.append({"ref": row.id, "error": f"search index: {e}"})
        except Exception as e:
            result.errors.append({"ref": row.id, "error": str(e)})
    return result


def _promote_why_rules(db: Session, source_id: str, target_id: str) -> PromotionStageResult:
    result = PromotionStageResult(attempted=False)
    if not settings.WHY_RULES_ENABLED:
        return result
    result.attempted = True

    from app.domain.why_rules import crud as why_crud
    from app.domain.why_rules.schemas import WhyRuleCreate

    for row in why_crud.list_why_rules(db, source_id):
        try:
            why_crud.create_why_rule(
                db, target_id,
                WhyRuleCreate(rule_name=row.rule_name, rule_description=row.rule_description),
                added_by=row.added_by,
            )
            result.created += 1
        except Exception as e:
            result.errors.append({"ref": row.id, "error": str(e)})
    return result


# ── Steps 6-7: table curation / relationships / dimensions ───────────────────
# All three are schema-dependent — matched onto the target's own DbTable rows
# by name (same table_name-or-full_name convention app/api/schema_router.py's
# _find_table_by_name already uses), never copying the target's physical
# facts (row_count, sample_values, raw columns) themselves — the target's own
# extraction owns those. Nothing here runs unless the target already has an
# extracted schema.

def _build_name_index(target_rows) -> dict[str, tuple]:
    from app.domain.connection import crud as conn_crud
    index: dict[str, tuple] = {}
    for row in target_rows:
        info = conn_crud.deserialize_db_table(row)
        index[info.table_name] = (info, row)
        index[info.full_name] = (info, row)
    return index


def _promote_table_curation(
    db: Session, source_id: str, target_id: str, target_by_name: dict[str, tuple],
    warnings: list[PromotionWarning],
) -> tuple[PromotionStageResult, PromotionStageResult]:
    from app.domain.connection import crud as conn_crud

    curation_result = PromotionStageResult(attempted=False)
    relationship_result = PromotionStageResult(attempted=False)

    if not target_by_name:
        warnings.append(PromotionWarning(
            stage="table_curation", code="no_target_schema",
            message="Target has no extracted schema yet — connect a data source and extract its "
                    "schema before table curation/relationships can be promoted.",
        ))
        return curation_result, relationship_result

    curation_result.attempted = True
    relationship_result.attempted = True

    target_connections = conn_crud.list_connections(db, target_id)
    target_connection_id = target_connections[0].id if target_connections else None

    for src_row in conn_crud.list_db_tables_by_workspace(db, source_id):
        src = conn_crud.deserialize_db_table(src_row)
        match = target_by_name.get(src.table_name) or target_by_name.get(src.full_name)
        if match is None:
            curation_result.skipped += 1
            warnings.append(PromotionWarning(
                stage="table_curation", code="table_not_found",
                message=f"Table '{src.full_name}' not found on the target — curation skipped for it.",
                source_ref=src.full_name,
            ))
            continue
        tgt, _tgt_row = match

        # Table-level curated fields — must match PATCH /schema/tables/{name}'s
        # own field set exactly (app/api/schema_router.py:186-246) or promotion
        # silently drops whatever that endpoint added since this list was
        # last checked against it.
        tgt.description = src.description
        tgt.kpi_summary = src.kpi_summary
        tgt.business_domain = src.business_domain
        tgt.is_active = src.is_active
        tgt.grain_level = src.grain_level
        tgt.no_temporal_grain = src.no_temporal_grain

        # Column-level curated fields — same three the PATCH endpoint accepts
        # per column (description/annotation/is_active). Iterate every source
        # column, not just ones with a non-null annotation — a column can be
        # curated via description or is_active alone, with no annotation at
        # all, and the old code skipped those entirely.
        target_columns_by_name = {c.name: c for c in tgt.columns}
        for src_col in src.columns:
            has_curation = (
                src_col.description is not None
                or src_col.annotation is not None
                or not src_col.is_active
            )
            if not has_curation:
                continue
            tgt_col = target_columns_by_name.get(src_col.name)
            if tgt_col is None:
                curation_result.skipped += 1
                warnings.append(PromotionWarning(
                    stage="table_curation", code="column_not_found",
                    message=f"Column '{src.full_name}.{src_col.name}' not found on the target — "
                            f"its curation was skipped.",
                    source_ref=f"{src.full_name}.{src_col.name}", target_ref=src.full_name,
                ))
                continue
            tgt_col.description = src_col.description
            tgt_col.annotation = src_col.annotation
            # Same guard PATCH /schema/tables/{name} enforces (schema_router.py
            # ~230) — a primary key can't be deactivated, since joins/relationships
            # depend on it staying in the SQL context.
            if not src_col.is_active and tgt_col.is_primary_key:
                warnings.append(PromotionWarning(
                    stage="table_curation", code="pk_column_cannot_deactivate",
                    message=f"Column '{src.full_name}.{src_col.name}' is deactivated on the source but "
                            f"is a primary key on the target — left active.",
                    source_ref=f"{src.full_name}.{src_col.name}", target_ref=src.full_name,
                ))
            else:
                tgt_col.is_active = src_col.is_active
        curation_result.created += 1

        # Only genuinely curated relationships (added via POST /relationships)
        # are promoted — auto-inferred ones (is_user_defined=False) are the
        # target's own extraction's job to (re)detect, not source's to dictate.
        # Target's own auto-inferred relationships are preserved untouched.
        curated_source_rels = [r for r in src.inferred_relationships if r.is_user_defined]
        preserved_target_rels = [r for r in tgt.inferred_relationships if not r.is_user_defined]
        new_curated_rels = []
        for rel in curated_source_rels:
            to_match = target_by_name.get(rel.to_table)
            if to_match is None:
                relationship_result.skipped += 1
                warnings.append(PromotionWarning(
                    stage="relationships", code="relationship_target_missing",
                    message=f"Relationship {src.full_name}.{rel.from_column} -> {rel.to_table}.{rel.to_column}: "
                            f"target table '{rel.to_table}' not found — relationship dropped.",
                    source_ref=f"{src.full_name}.{rel.from_column}", target_ref=rel.to_table,
                ))
                continue
            to_table_info, _ = to_match
            if rel.to_column not in {c.name for c in to_table_info.columns}:
                relationship_result.skipped += 1
                warnings.append(PromotionWarning(
                    stage="relationships", code="relationship_column_missing",
                    message=f"Relationship {src.full_name}.{rel.from_column} -> {rel.to_table}.{rel.to_column}: "
                            f"target column not found — relationship dropped.",
                    source_ref=f"{src.full_name}.{rel.from_column}",
                    target_ref=f"{rel.to_table}.{rel.to_column}",
                ))
                continue
            new_curated_rels.append(rel.model_copy(update={"id": str(uuid.uuid4()), "from_table": tgt.full_name}))
            relationship_result.created += 1
        tgt.inferred_relationships = preserved_target_rels + new_curated_rels

        conn_crud.upsert_db_table(db, target_connection_id, target_id, tgt)
        try:
            from app.search.client import azure_search_client
            azure_search_client.upsert_table(target_id, tgt)
        except Exception as e:
            curation_result.errors.append({"ref": tgt.full_name, "error": f"search index: {e}"})

    return curation_result, relationship_result


def _promote_dimensions(
    db: Session, source_id: str, target_id: str, target_by_name: dict[str, tuple],
    warnings: list[PromotionWarning],
) -> PromotionStageResult:
    """Its own atomic unit, separate from _wipe_promotable_rows — deliberately
    NOT wiped when the target has no schema yet, so a re-promotion attempted
    while the target's connection is temporarily missing can't destroy
    working target dimensions it would then be unable to repopulate."""
    result = PromotionStageResult(attempted=False)
    if not target_by_name:
        warnings.append(PromotionWarning(
            stage="dimensions", code="no_target_schema",
            message="Target has no extracted schema yet — existing target dimensions were left "
                    "untouched, nothing new was promoted.",
        ))
        return result
    result.attempted = True

    from app.domain.dimensions import crud as dim_crud
    from app.domain.dimensions.schemas import SearchableDimensionCreate, SearchableDimensionUpdate

    for row in dim_crud.list_dimensions(db, target_id):
        dim_crud.delete_dimension(db, target_id, row.id)

    for row in dim_crud.list_dimensions(db, source_id):
        match = target_by_name.get(row.table_name)
        if match is None:
            result.skipped += 1
            warnings.append(PromotionWarning(
                stage="dimensions", code="table_not_found",
                message=f"Dimension '{row.label}' references table '{row.table_name}', not found "
                        f"on target — skipped.",
                source_ref=f"{row.table_name}.{row.column_name}",
            ))
            continue
        target_info, _ = match
        if row.column_name not in {c.name for c in target_info.columns}:
            result.skipped += 1
            warnings.append(PromotionWarning(
                stage="dimensions", code="column_not_found",
                message=f"Dimension '{row.label}' references column "
                        f"'{row.table_name}.{row.column_name}', not found on target — skipped.",
                source_ref=f"{row.table_name}.{row.column_name}",
            ))
            continue
        new_dim = dim_crud.create_dimension(
            db, target_id,
            SearchableDimensionCreate(
                key=row.key, label=row.label, table_name=row.table_name, column_name=row.column_name,
            ),
        )
        if not row.is_active:
            dim_crud.update_dimension(db, target_id, new_dim.id, SearchableDimensionUpdate(is_active=False))
        result.created += 1
    return result
