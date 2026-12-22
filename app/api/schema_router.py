import logging
import uuid
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.deps import (
    get_current_user,
    get_db,
    require_workspace_editor,
    require_workspace_unlocked,
    require_workspace_viewer,
)
from app.db.models.user import User
from app.domain.connection import crud, service
from app.domain.connection.schemas import (
    AddRelationshipRequest,
    BulkAddRelationshipsResponse,
    DeleteRelationshipRequest,
    UpdateRelationshipRequest,
)
from app.domain.connection.types import RelationshipInfo, TableInfo

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/workspaces/{workspace_id}/connections/{connection_id}/schema",
    tags=["schema"],
    dependencies=[Depends(require_workspace_viewer)],
)


# ── Request / response models ─────────────────────────────────────────────────

class ExtractRequest(BaseModel):
    selected_tables: list[str]


class EnrichRequest(BaseModel):
    table_names: Optional[list[str]] = None


class TablePatchRequest(BaseModel):
    description: Optional[str] = None
    kpi_summary: Optional[str] = None
    business_domain: Optional[str] = None
    columns: Optional[list[dict]] = None
    is_active: Optional[bool] = None
    grain_level: Optional[int] = None


# ── Helpers ───────────────────────────────────────────────────────────────────

def _require_connection(db: Session, connection_id: str):
    conn = crud.get_connection(db, connection_id)
    if conn is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Connection not found")
    return conn


# ── Routes ────────────────────────────────────────────────────────────────────

@router.post("/list-tables")
async def list_tables(
    workspace_id: str,
    connection_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _role: str = Depends(require_workspace_editor),
):
    _require_connection(db, connection_id)
    tables = await service.list_source_tables(db, connection_id)
    return {"tables": tables, "count": len(tables)}


@router.post("/extract")
def extract(
    workspace_id: str,
    connection_id: str,
    body: ExtractRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    conn = _require_connection(db, connection_id)
    if not body.selected_tables:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="selected_tables cannot be empty")
    if conn.processing_status in ("extracting", "processing"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Extraction/enrichment already in progress (status: '{conn.processing_status}')",
        )

    crud.update_processing_status(db, connection_id, "extracting", progress=0, total=len(body.selected_tables))
    background_tasks.add_task(
        service.extract_selected_tables_background,
        connection_id=connection_id,
        workspace_id=workspace_id,
        selected_full_names=body.selected_tables,
    )
    return {"status": "extracting", "selected_count": len(body.selected_tables)}


@router.get("/status")
def get_status(
    workspace_id: str,
    connection_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    conn = _require_connection(db, connection_id)
    table_count = crud.count_db_tables(db, connection_id)
    return {
        "status": conn.processing_status,
        "progress": conn.processing_progress,
        "total": conn.processing_total,
        "table_count": table_count,
        "error": conn.error_message,
    }


@router.post("/enrich")
def enrich(
    workspace_id: str,
    connection_id: str,
    body: EnrichRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    conn = _require_connection(db, connection_id)
    if conn.processing_status in ("extracting", "processing"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Extraction/enrichment already in progress (status: '{conn.processing_status}')",
        )
    if conn.processing_status not in ("ready", "done"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Enrichment requires status 'ready' or 'done', current status is '{conn.processing_status}'",
        )

    crud.update_processing_status(db, connection_id, "processing", progress=0)
    background_tasks.add_task(
        service.run_enrichment_background,
        connection_id=connection_id,
        workspace_id=workspace_id,
        table_names=body.table_names,
    )
    return {"status": "processing"}


@router.get("/tables")
def list_tables_extracted(
    workspace_id: str,
    connection_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _require_connection(db, connection_id)
    rows = crud.list_db_tables(db, connection_id, workspace_id)
    return [crud.deserialize_db_table(r).model_dump() for r in rows]


@router.get("/tables/{table_name}")
def get_table(
    workspace_id: str,
    connection_id: str,
    table_name: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _require_connection(db, connection_id)
    row = crud.get_db_table(db, connection_id, table_name)
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Table not found")
    return crud.deserialize_db_table(row).model_dump()


@router.patch("/tables/{table_name}")
def patch_table(
    workspace_id: str,
    connection_id: str,
    table_name: str,
    body: TablePatchRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    _require_connection(db, connection_id)
    row = crud.get_db_table(db, connection_id, table_name)
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Table not found")

    table = crud.deserialize_db_table(row)

    if body.description is not None:
        table.description = body.description
    if body.kpi_summary is not None:
        table.kpi_summary = body.kpi_summary
    if body.business_domain is not None:
        table.business_domain = body.business_domain
    if body.columns is not None:
        # Merge column-level updates by name
        col_map = {c.name: c for c in table.columns}
        for col_patch in body.columns:
            name = col_patch.get("name")
            if name and name in col_map:
                col = col_map[name]
                if "description" in col_patch:
                    col.description = col_patch["description"]
                if "annotation" in col_patch:
                    col.annotation = col_patch["annotation"]
                if "is_active" in col_patch:
                    if col_patch["is_active"] is False and col.is_primary_key:
                        raise HTTPException(
                            status_code=status.HTTP_400_BAD_REQUEST,
                            detail=f"Cannot deactivate primary key column '{name}' — it's required "
                                   "for joins/relationships to remain valid in the SQL context.",
                        )
                    col.is_active = col_patch["is_active"]
    if body.is_active is not None:
        table.is_active = body.is_active
    if body.grain_level is not None:
        table.grain_level = body.grain_level

    crud.upsert_db_table(db, connection_id, workspace_id, table)
    return crud.deserialize_db_table(crud.get_db_table(db, connection_id, table_name)).model_dump()


@router.delete("/tables/{table_name}", status_code=status.HTTP_204_NO_CONTENT)
def delete_table(
    workspace_id: str,
    connection_id: str,
    table_name: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    """
    Hard-delete a table from the extracted schema. Refuses if any other table
    has a relationship (foreign key or inferred/user-defined) pointing at it —
    delete/edit those relationships first.
    """
    _require_connection(db, connection_id)
    target, row = _find_table_by_name(db, connection_id, workspace_id, table_name)

    target_names = {target.table_name, target.full_name}
    referencing: list[str] = []
    for other_row in crud.list_db_tables(db, connection_id, workspace_id):
        other = crud.deserialize_db_table(other_row)
        if other.full_name == target.full_name:
            continue
        for rel in list(other.foreign_keys) + list(other.inferred_relationships):
            to_short = rel.to_table.split(".")[-1] if rel.to_table else ""
            if rel.to_table in target_names or to_short in target_names:
                referencing.append(other.full_name)
                break

    if referencing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Cannot delete '{target.full_name}' — it is referenced by relationships from: "
                f"{', '.join(sorted(set(referencing)))}. Remove those relationships first."
            ),
        )

    crud.delete_db_table(db, connection_id, table_name)
    try:
        from app.search.client import azure_search_client
        azure_search_client.delete_table(workspace_id, target.full_name)
    except Exception as e:
        logger.warning(f"Azure Search delete failed for {target.full_name}: {e}")


# ── Relationship helpers ──────────────────────────────────────────────────────

def _reindex_table(workspace_id: str, table: TableInfo):
    """Re-index a single table to Azure Search (non-fatal)."""
    try:
        from app.search.client import azure_search_client
        azure_search_client.upsert_table(workspace_id, table)
    except Exception as e:
        logger.warning(f"Azure Search re-index failed for {table.table_name}: {e}")


def _find_table_by_name(
    db: Session, connection_id: str, workspace_id: str, table_name: str
) -> tuple[TableInfo, object]:
    """Return (TableInfo, DbTable row) matching table_name or full_name. Raises 404 if not found."""
    rows = crud.list_db_tables(db, connection_id, workspace_id)
    for row in rows:
        t = crud.deserialize_db_table(row)
        if t.table_name == table_name or t.full_name == table_name:
            return t, row
    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Table '{table_name}' not found")


def _normalize_table_name(name: str) -> str:
    if not name:
        return ""
    return name.strip().lower().split(".")[-1]


def _relationships_match(
    from_t1: str, from_c1: str, to_t1: str, to_c1: str,
    from_t2: str, from_c2: str, to_t2: str, to_c2: str,
) -> bool:
    ft1, fc1, tt1, tc1 = _normalize_table_name(from_t1), (from_c1 or "").strip().lower(), _normalize_table_name(to_t1), (to_c1 or "").strip().lower()
    ft2, fc2, tt2, tc2 = _normalize_table_name(from_t2), (from_c2 or "").strip().lower(), _normalize_table_name(to_t2), (to_c2 or "").strip().lower()
    # Forward match
    if ft1 == ft2 and tt1 == tt2 and fc1 == fc2 and tc1 == tc2:
        return True
    # Reverse / symmetrical match
    if ft1 == tt2 and tt1 == ft2 and fc1 == tc2 and tc1 == fc2:
        return True
    return False


def _relationship_exists(tables_dict: dict, from_table: str, from_col: str, to_table: str, to_col: str) -> bool:
    for t in tables_dict.values():
        for existing in list(getattr(t, "foreign_keys", []) or []) + list(getattr(t, "inferred_relationships", []) or []):
            e_from_t = getattr(existing, "from_table", None) or t.full_name
            e_from_c = getattr(existing, "from_column", "")
            e_to_t = getattr(existing, "to_table", "")
            e_to_c = getattr(existing, "to_column", "")
            if _relationships_match(from_table, from_col, to_table, to_col, e_from_t, e_from_c, e_to_t, e_to_c):
                return True
    return False


# ── Relationship endpoints ────────────────────────────────────────────────────

@router.post("/relationships", status_code=status.HTTP_201_CREATED)
def add_relationship(
    workspace_id: str,
    connection_id: str,
    body: AddRelationshipRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    _require_connection(db, connection_id)
    table, _ = _find_table_by_name(db, connection_id, workspace_id, body.table_name)

    rows = crud.list_db_tables(db, connection_id, workspace_id)
    tables_by_name = {crud.deserialize_db_table(r).full_name.lower(): crud.deserialize_db_table(r) for r in rows}
    if _relationship_exists(tables_by_name, table.full_name, body.from_column, body.to_table, body.to_column):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Relationship between '{table.full_name}.{body.from_column}' and '{body.to_table}.{body.to_column}' already exists",
        )

    rel = RelationshipInfo(
        id=str(uuid.uuid4()),
        from_table=table.full_name,
        from_column=body.from_column,
        to_table=body.to_table,
        to_column=body.to_column,
        relationship_type=body.relationship_type,
        relationship_label=body.relationship_label,
        join_instruction=body.join_instruction,
        is_user_defined=True,
    )
    table.inferred_relationships.append(rel)
    crud.upsert_db_table(db, connection_id, workspace_id, table)
    _reindex_table(workspace_id, table)
    return rel.model_dump()


@router.post("/relationships/bulk", response_model=BulkAddRelationshipsResponse, status_code=status.HTTP_201_CREATED)
def bulk_add_relationships(
    workspace_id: str,
    connection_id: str,
    body: list[AddRelationshipRequest],
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    """
    Bulk add relationships with deduplication.
    Checks both foreign_keys and inferred_relationships across all tables.
    If a relationship already exists (in either direction), it is skipped.
    Only new, non-existing relationships are added.
    """
    _require_connection(db, connection_id)
    rows = crud.list_db_tables(db, connection_id, workspace_id)
    tables_by_name: dict[str, TableInfo] = {}
    for row in rows:
        t = crud.deserialize_db_table(row)
        tables_by_name[t.table_name.lower()] = t
        tables_by_name[t.full_name.lower()] = t

    created_rels = []
    skipped_rels = []
    error_details = []
    modified_tables = set()

    for idx, item in enumerate(body):
        try:
            tbl_key = item.table_name.strip().lower()
            table = tables_by_name.get(tbl_key) or tables_by_name.get(tbl_key.split(".")[-1])
            if table is None:
                error_details.append({
                    "index": idx,
                    "relationship": item.model_dump(),
                    "error": f"Source table '{item.table_name}' not found",
                })
                continue

            if _relationship_exists(tables_by_name, table.full_name, item.from_column, item.to_table, item.to_column):
                skipped_rels.append({
                    "index": idx,
                    "relationship": item.model_dump(),
                    "reason": f"Relationship between '{table.full_name}.{item.from_column}' and '{item.to_table}.{item.to_column}' already exists",
                })
                continue

            rel = RelationshipInfo(
                id=str(uuid.uuid4()),
                from_table=table.full_name,
                from_column=item.from_column,
                to_table=item.to_table,
                to_column=item.to_column,
                relationship_type=item.relationship_type or "MANY_TO_ONE",
                relationship_label=item.relationship_label,
                join_instruction=item.join_instruction,
                is_user_defined=True,
            )
            table.inferred_relationships.append(rel)
            modified_tables.add(table.full_name)
            created_rels.append(rel.model_dump())

        except Exception as e:
            error_details.append({
                "index": idx,
                "relationship": item.model_dump() if hasattr(item, "model_dump") else str(item),
                "error": str(e),
            })

    # Persist modified tables
    for table_full_name in modified_tables:
        tbl = tables_by_name[table_full_name.lower()]
        crud.upsert_db_table(db, connection_id, workspace_id, tbl)
        _reindex_table(workspace_id, tbl)

    return BulkAddRelationshipsResponse(
        total=len(body),
        created=len(created_rels),
        skipped=len(skipped_rels),
        errors=len(error_details),
        created_relationships=created_rels,
        skipped_relationships=skipped_rels,
        error_details=error_details,
    )


@router.put("/relationships/{relationship_id}")
def update_relationship(
    workspace_id: str,
    connection_id: str,
    relationship_id: str,
    body: UpdateRelationshipRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    _require_connection(db, connection_id)
    rows = crud.list_db_tables(db, connection_id, workspace_id)

    for row in rows:
        table = crud.deserialize_db_table(row)
        for rel in table.inferred_relationships:
            if rel.id == relationship_id:
                if body.from_column is not None:
                    rel.from_column = body.from_column
                if body.to_table is not None:
                    rel.to_table = body.to_table
                if body.to_column is not None:
                    rel.to_column = body.to_column
                if body.relationship_type is not None:
                    rel.relationship_type = body.relationship_type
                if body.relationship_label is not None:
                    rel.relationship_label = body.relationship_label
                if body.join_instruction is not None:
                    rel.join_instruction = body.join_instruction
                rel.is_user_defined = True
                crud.upsert_db_table(db, connection_id, workspace_id, table)
                _reindex_table(workspace_id, table)
                return rel.model_dump()

        # FK: label/join_instruction only
        for rel in table.foreign_keys:
            if rel.id == relationship_id:
                if body.relationship_label is not None:
                    rel.relationship_label = body.relationship_label
                if body.join_instruction is not None:
                    rel.join_instruction = body.join_instruction
                rel.is_user_defined = True
                crud.upsert_db_table(db, connection_id, workspace_id, table)
                _reindex_table(workspace_id, table)
                return rel.model_dump()

    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Relationship not found")


@router.delete("/relationships/{relationship_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_relationship_by_id(
    workspace_id: str,
    connection_id: str,
    relationship_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    _require_connection(db, connection_id)
    rows = crud.list_db_tables(db, connection_id, workspace_id)

    for row in rows:
        table = crud.deserialize_db_table(row)
        before = len(table.inferred_relationships)
        table.inferred_relationships = [
            r for r in table.inferred_relationships if r.id != relationship_id
        ]
        if len(table.inferred_relationships) < before:
            crud.upsert_db_table(db, connection_id, workspace_id, table)
            _reindex_table(workspace_id, table)
            return

    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Relationship not found")


@router.delete("/relationship", status_code=status.HTTP_204_NO_CONTENT)
def delete_relationship_by_match(
    workspace_id: str,
    connection_id: str,
    body: DeleteRelationshipRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    _require_connection(db, connection_id)
    table, _ = _find_table_by_name(db, connection_id, workspace_id, body.table_name)

    before = len(table.inferred_relationships)
    table.inferred_relationships = [
        r for r in table.inferred_relationships
        if not (
            r.from_column == body.from_column
            and r.to_table == body.to_table
            and r.to_column == body.to_column
        )
    ]
    if len(table.inferred_relationships) == before:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Relationship not found")

    crud.upsert_db_table(db, connection_id, workspace_id, table)
    _reindex_table(workspace_id, table)
