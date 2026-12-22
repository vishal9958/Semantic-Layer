import logging

from fastapi import APIRouter, Depends, HTTPException

logger = logging.getLogger(__name__)
from sqlalchemy.orm import Session

from app.api.deps import (
    get_current_user,
    get_db,
    require_user_or_mcp_token,
    require_workspace_editor,
    require_workspace_unlocked,
    require_workspace_viewer,
    require_workspace_viewer_flex,
)
from app.domain.ontology import crud
from app.domain.ontology.schemas import (
    BusinessRuleCreate,
    BusinessRuleRead,
    BusinessRuleUpdate,
    OntologyTermCreate,
    OntologyTermRead,
    OntologyTermUpdate,
    QueryExampleCreate,
    QueryExampleRead,
    QueryExampleUpdate,
    TribalKnowledgeCreate,
    TribalKnowledgeRead,
    TribalKnowledgeUpdate,
)

router = APIRouter(
    prefix="/api/workspaces/{workspace_id}/ontology",
    tags=["Ontology"],
    dependencies=[Depends(get_current_user), Depends(require_workspace_viewer)],
)

# Separate router (same prefix, no blanket Bearer-only dependency) for endpoints
# that also need to be reachable by external service-to-service callers using
# an mcp_token instead of a frontend session JWT.
public_router = APIRouter(
    prefix="/api/workspaces/{workspace_id}/ontology",
    tags=["Ontology"],
    dependencies=[Depends(require_workspace_viewer_flex)],
)


# ── Summary ────────────────────────────────────────────────────────────────────

@router.get("")
def get_summary(workspace_id: str, db: Session = Depends(get_db)):
    """Return all four entity lists for a workspace in one call."""
    return {
        "terms": crud.list_terms(db, workspace_id),
        "examples": crud.list_examples(db, workspace_id),
        "rules": crud.list_rules(db, workspace_id),
        "tribal": crud.list_tribal(db, workspace_id),
    }


# ── OntologyTerms ─────────────────────────────────────────────────────────────

@public_router.get("/terms", response_model=list[OntologyTermRead])
def list_terms(
    workspace_id: str,
    db: Session = Depends(get_db),
    user_id: str = Depends(require_user_or_mcp_token),
):
    """Auth: Bearer token (frontend) or mcp_token query param (service-to-service)."""
    return crud.list_terms(db, workspace_id)


@router.get("/terms/{term_id}", response_model=OntologyTermRead)
def get_term(workspace_id: str, term_id: str, db: Session = Depends(get_db)):
    item = crud.get_term(db, workspace_id, term_id)
    if not item:
        raise HTTPException(status_code=404, detail="Term not found")
    return item


@router.post("/terms", response_model=OntologyTermRead, status_code=201)
def create_term(
    workspace_id: str, data: OntologyTermCreate, db: Session = Depends(get_db),
    _role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    item = crud.create_term(db, workspace_id, data)
    try:
        from app.search.client import azure_search_client
        azure_search_client.upsert_term(workspace_id, item)
    except Exception as e:
        logger.warning(f"Azure Search sync failed: {e}")
    return item


@router.patch("/terms/{term_id}", response_model=OntologyTermRead)
def update_term(
    workspace_id: str, term_id: str, data: OntologyTermUpdate, db: Session = Depends(get_db),
    _role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    item = crud.update_term(db, workspace_id, term_id, data)
    if not item:
        raise HTTPException(status_code=404, detail="Term not found")
    try:
        from app.search.client import azure_search_client
        azure_search_client.upsert_term(workspace_id, item)
    except Exception as e:
        logger.warning(f"Azure Search sync failed: {e}")
    return item


@router.delete("/terms/{term_id}", status_code=204)
def delete_term(
    workspace_id: str, term_id: str, db: Session = Depends(get_db),
    _role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    if not crud.delete_term(db, workspace_id, term_id):
        raise HTTPException(status_code=404, detail="Term not found")
    try:
        from app.search.client import azure_search_client
        azure_search_client.delete_term(workspace_id, term_id)
    except Exception as e:
        logger.warning(f"Azure Search delete failed: {e}")


@router.delete("/terms")
def delete_all_terms(
    workspace_id: str, db: Session = Depends(get_db),
    _role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    """
    Delete every ontology term in this workspace, from the database and from the
    Azure AI Search index. Irreversible — meant for a full ontology reset, not
    routine cleanup (use DELETE /terms/{term_id} to remove a single term).

    Returns {"deleted": <db rows removed>, "search_deleted": <index documents
    removed>, "search_error": <message or null>}. The index is cleared by
    workspace_id rather than by the deleted term ids, so `search_deleted` can
    exceed `deleted` when orphaned index documents are cleaned up too. If
    `search_error` is set, the database is already cleared but the index
    wasn't — call this again to finish; it is safe to repeat.
    """
    deleted = crud.delete_all_terms(db, workspace_id)
    search_deleted, search_error = 0, None
    try:
        from app.search.client import azure_search_client
        search_deleted = azure_search_client.delete_all_terms(workspace_id)
    except Exception as e:
        logger.error(f"Azure Search bulk term delete failed for workspace {workspace_id}: {e}")
        search_error = str(e)
    return {"deleted": deleted, "search_deleted": search_deleted, "search_error": search_error}


@router.post("/terms/{term_id}/toggle", response_model=OntologyTermRead)
def toggle_term(
    workspace_id: str, term_id: str, db: Session = Depends(get_db),
    _role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    item = crud.toggle_term(db, workspace_id, term_id)
    if not item:
        raise HTTPException(status_code=404, detail="Term not found")
    try:
        from app.search.client import azure_search_client
        azure_search_client.upsert_term(workspace_id, item)
    except Exception as e:
        logger.warning(f"Azure Search sync failed: {e}")
    return item


# ── QueryExamples ─────────────────────────────────────────────────────────────

@router.get("/examples", response_model=list[QueryExampleRead])
def list_examples(workspace_id: str, db: Session = Depends(get_db)):
    return crud.list_examples(db, workspace_id)


@router.get("/examples/{example_id}", response_model=QueryExampleRead)
def get_example(workspace_id: str, example_id: str, db: Session = Depends(get_db)):
    item = crud.get_example(db, workspace_id, example_id)
    if not item:
        raise HTTPException(status_code=404, detail="Example not found")
    return item


@router.post("/examples", response_model=QueryExampleRead, status_code=201)
def create_example(
    workspace_id: str, data: QueryExampleCreate, db: Session = Depends(get_db),
    _role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    item = crud.create_example(db, workspace_id, data)
    try:
        from app.search.client import azure_search_client
        azure_search_client.upsert_example(workspace_id, item)
    except Exception as e:
        logger.warning(f"Azure Search sync failed: {e}")
    return item


@router.patch("/examples/{example_id}", response_model=QueryExampleRead)
def update_example(
    workspace_id: str, example_id: str, data: QueryExampleUpdate, db: Session = Depends(get_db),
    _role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    item = crud.update_example(db, workspace_id, example_id, data)
    if not item:
        raise HTTPException(status_code=404, detail="Example not found")
    try:
        from app.search.client import azure_search_client
        azure_search_client.upsert_example(workspace_id, item)
    except Exception as e:
        logger.warning(f"Azure Search sync failed: {e}")
    return item


@router.delete("/examples/{example_id}", status_code=204)
def delete_example(
    workspace_id: str, example_id: str, db: Session = Depends(get_db),
    _role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    if not crud.delete_example(db, workspace_id, example_id):
        raise HTTPException(status_code=404, detail="Example not found")
    try:
        from app.search.client import azure_search_client
        azure_search_client.delete_example(workspace_id, example_id)
    except Exception as e:
        logger.warning(f"Azure Search delete failed: {e}")


@router.post("/examples/{example_id}/toggle", response_model=QueryExampleRead)
def toggle_example(
    workspace_id: str, example_id: str, db: Session = Depends(get_db),
    _role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    item = crud.toggle_example(db, workspace_id, example_id)
    if not item:
        raise HTTPException(status_code=404, detail="Example not found")
    try:
        from app.search.client import azure_search_client
        azure_search_client.upsert_example(workspace_id, item)
    except Exception as e:
        logger.warning(f"Azure Search sync failed: {e}")
    return item


# ── BusinessRules ─────────────────────────────────────────────────────────────

@router.get("/rules", response_model=list[BusinessRuleRead])
def list_rules(workspace_id: str, db: Session = Depends(get_db)):
    return crud.list_rules(db, workspace_id)


@router.get("/rules/{rule_id}", response_model=BusinessRuleRead)
def get_rule(workspace_id: str, rule_id: str, db: Session = Depends(get_db)):
    item = crud.get_rule(db, workspace_id, rule_id)
    if not item:
        raise HTTPException(status_code=404, detail="Rule not found")
    return item


@router.post("/rules", response_model=BusinessRuleRead, status_code=201)
def create_rule(
    workspace_id: str, data: BusinessRuleCreate, db: Session = Depends(get_db),
    _role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    item = crud.create_rule(db, workspace_id, data)
    try:
        from app.search.client import azure_search_client
        azure_search_client.upsert_rule(workspace_id, item)
    except Exception as e:
        logger.warning(f"Azure Search sync failed: {e}")
    return item


@router.patch("/rules/{rule_id}", response_model=BusinessRuleRead)
def update_rule(
    workspace_id: str, rule_id: str, data: BusinessRuleUpdate, db: Session = Depends(get_db),
    _role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    item = crud.update_rule(db, workspace_id, rule_id, data)
    if not item:
        raise HTTPException(status_code=404, detail="Rule not found")
    try:
        from app.search.client import azure_search_client
        azure_search_client.upsert_rule(workspace_id, item)
    except Exception as e:
        logger.warning(f"Azure Search sync failed: {e}")
    return item


@router.delete("/rules/{rule_id}", status_code=204)
def delete_rule(
    workspace_id: str, rule_id: str, db: Session = Depends(get_db),
    _role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    if not crud.delete_rule(db, workspace_id, rule_id):
        raise HTTPException(status_code=404, detail="Rule not found")
    try:
        from app.search.client import azure_search_client
        azure_search_client.delete_rule(workspace_id, rule_id)
    except Exception as e:
        logger.warning(f"Azure Search delete failed: {e}")


@router.post("/rules/{rule_id}/toggle", response_model=BusinessRuleRead)
def toggle_rule(
    workspace_id: str, rule_id: str, db: Session = Depends(get_db),
    _role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    item = crud.toggle_rule(db, workspace_id, rule_id)
    if not item:
        raise HTTPException(status_code=404, detail="Rule not found")
    try:
        from app.search.client import azure_search_client
        azure_search_client.upsert_rule(workspace_id, item)
    except Exception as e:
        logger.warning(f"Azure Search sync failed: {e}")
    return item


# ── TribalKnowledge ───────────────────────────────────────────────────────────

@router.get("/tribal", response_model=list[TribalKnowledgeRead])
def list_tribal(workspace_id: str, db: Session = Depends(get_db)):
    return crud.list_tribal(db, workspace_id)


@router.get("/tribal/{tribal_id}", response_model=TribalKnowledgeRead)
def get_tribal(workspace_id: str, tribal_id: str, db: Session = Depends(get_db)):
    item = crud.get_tribal(db, workspace_id, tribal_id)
    if not item:
        raise HTTPException(status_code=404, detail="Tribal knowledge not found")
    return item


@router.post("/tribal", response_model=TribalKnowledgeRead, status_code=201)
def create_tribal(
    workspace_id: str, data: TribalKnowledgeCreate, db: Session = Depends(get_db),
    _role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    item = crud.create_tribal(db, workspace_id, data)
    try:
        from app.search.client import azure_search_client
        azure_search_client.upsert_tribal(workspace_id, item)
    except Exception as e:
        logger.warning(f"Azure Search sync failed: {e}")
    return item


@router.patch("/tribal/{tribal_id}", response_model=TribalKnowledgeRead)
def update_tribal(
    workspace_id: str, tribal_id: str, data: TribalKnowledgeUpdate, db: Session = Depends(get_db),
    _role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    item = crud.update_tribal(db, workspace_id, tribal_id, data)
    if not item:
        raise HTTPException(status_code=404, detail="Tribal knowledge not found")
    try:
        from app.search.client import azure_search_client
        azure_search_client.upsert_tribal(workspace_id, item)
    except Exception as e:
        logger.warning(f"Azure Search sync failed: {e}")
    return item


@router.delete("/tribal/{tribal_id}", status_code=204)
def delete_tribal(
    workspace_id: str, tribal_id: str, db: Session = Depends(get_db),
    _role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    if not crud.delete_tribal(db, workspace_id, tribal_id):
        raise HTTPException(status_code=404, detail="Tribal knowledge not found")
    try:
        from app.search.client import azure_search_client
        azure_search_client.delete_tribal(workspace_id, tribal_id)
    except Exception as e:
        logger.warning(f"Azure Search delete failed: {e}")


@router.post("/tribal/{tribal_id}/toggle", response_model=TribalKnowledgeRead)
def toggle_tribal(
    workspace_id: str, tribal_id: str, db: Session = Depends(get_db),
    _role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    item = crud.toggle_tribal(db, workspace_id, tribal_id)
    if not item:
        raise HTTPException(status_code=404, detail="Tribal knowledge not found")
    try:
        from app.search.client import azure_search_client
        azure_search_client.upsert_tribal(workspace_id, item)
    except Exception as e:
        logger.warning(f"Azure Search sync failed: {e}")
    return item


# ── Bulk create ───────────────────────────────────────────────────────────────

def _bulk_response(created, errors, items, error_details):
    return {"created": created, "errors": errors, "items": items, "error_details": error_details}


@router.post("/terms/bulk", status_code=201)
def bulk_create_terms(
    workspace_id: str, data: list[OntologyTermCreate], db: Session = Depends(get_db),
    _role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    from app.search.client import azure_search_client
    items, error_details = [], []
    for i, entry in enumerate(data):
        try:
            item = crud.create_term(db, workspace_id, entry)
            items.append(item)
            try:
                azure_search_client.upsert_term(workspace_id, item)
            except Exception as e:
                logger.warning(f"Azure Search upsert_term failed for index {i}: {e}")
        except Exception as e:
            error_details.append({"index": i, "error": str(e)})
    return _bulk_response(len(items), len(error_details), items, error_details)


@router.post("/examples/bulk", status_code=201)
def bulk_create_examples(
    workspace_id: str, data: list[QueryExampleCreate], db: Session = Depends(get_db),
    _role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    from app.search.client import azure_search_client
    items, error_details = [], []
    for i, entry in enumerate(data):
        try:
            item = crud.create_example(db, workspace_id, entry)
            items.append(item)
            try:
                azure_search_client.upsert_example(workspace_id, item)
            except Exception as e:
                logger.warning(f"Azure Search upsert_example failed for index {i}: {e}")
        except Exception as e:
            error_details.append({"index": i, "error": str(e)})
    return _bulk_response(len(items), len(error_details), items, error_details)


@router.post("/rules/bulk", status_code=201)
def bulk_create_rules(
    workspace_id: str, data: list[BusinessRuleCreate], db: Session = Depends(get_db),
    _role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    from app.search.client import azure_search_client
    items, error_details = [], []
    for i, entry in enumerate(data):
        try:
            item = crud.create_rule(db, workspace_id, entry)
            items.append(item)
            try:
                azure_search_client.upsert_rule(workspace_id, item)
            except Exception as e:
                logger.warning(f"Azure Search upsert_rule failed for index {i}: {e}")
        except Exception as e:
            error_details.append({"index": i, "error": str(e)})
    return _bulk_response(len(items), len(error_details), items, error_details)


@router.post("/tribal/bulk", status_code=201)
def bulk_create_tribal(
    workspace_id: str, data: list[TribalKnowledgeCreate], db: Session = Depends(get_db),
    _role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    from app.search.client import azure_search_client
    items, error_details = [], []
    for i, entry in enumerate(data):
        try:
            item = crud.create_tribal(db, workspace_id, entry)
            items.append(item)
            try:
                azure_search_client.upsert_tribal(workspace_id, item)
            except Exception as e:
                logger.warning(f"Azure Search upsert_tribal failed for index {i}: {e}")
        except Exception as e:
            error_details.append({"index": i, "error": str(e)})
    return _bulk_response(len(items), len(error_details), items, error_details)
