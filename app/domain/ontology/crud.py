import json
import uuid
from typing import List, Optional

from sqlalchemy.orm import Session

from app.db.models.ontology import (
    BusinessRuleModel,
    OntologyTermModel,
    QueryExampleModel,
    TribalKnowledgeModel,
)
from app.domain.ontology.schemas import (
    BusinessRuleCreate,
    BusinessRuleRead,
    BusinessRuleUpdate,
    OntologyTableMapping,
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


def _j(val) -> str:
    """Serialize a Python value to JSON string."""
    return json.dumps(val if val is not None else [])


def _loads(val: Optional[str], default=None):
    """Deserialize a JSON string, returning default on failure."""
    if default is None:
        default = []
    if not val:
        return default
    try:
        return json.loads(val)
    except Exception:
        return default


# ── OntologyTerm ──────────────────────────────────────────────────────────────

def _term_to_schema(row: OntologyTermModel) -> OntologyTermRead:
    mappings = [OntologyTableMapping(**m) for m in _loads(row.table_mappings_json)]
    return OntologyTermRead(
        id=row.id,
        workspace_id=row.workspace_id,
        term=row.term,
        category=row.category,
        group_name=row.group_name,
        definition=row.definition,
        formula=row.formula,
        condition=row.condition,
        synonyms=_loads(row.synonyms_json),
        table_mappings=mappings,
        notes=row.notes,
        data_scope=row.data_scope,
        is_active=row.is_active,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def list_terms(db: Session, workspace_id: str) -> List[OntologyTermRead]:
    rows = db.query(OntologyTermModel).filter_by(workspace_id=workspace_id).all()
    return [_term_to_schema(r) for r in rows]


def get_term(db: Session, workspace_id: str, term_id: str) -> Optional[OntologyTermRead]:
    row = db.query(OntologyTermModel).filter_by(workspace_id=workspace_id, id=term_id).first()
    return _term_to_schema(row) if row else None


def create_term(db: Session, workspace_id: str, data: OntologyTermCreate) -> OntologyTermRead:
    row = OntologyTermModel(
        id=str(uuid.uuid4()),
        workspace_id=workspace_id,
        term=data.term,
        category=data.category,
        group_name=data.group_name,
        definition=data.definition,
        formula=data.formula,
        condition=data.condition,
        synonyms_json=_j(data.synonyms),
        table_mappings_json=_j([m.model_dump() for m in data.table_mappings]),
        notes=data.notes,
        data_scope=data.data_scope,
        is_active=data.is_active,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return _term_to_schema(row)


def update_term(
    db: Session, workspace_id: str, term_id: str, data: OntologyTermUpdate
) -> Optional[OntologyTermRead]:
    row = db.query(OntologyTermModel).filter_by(workspace_id=workspace_id, id=term_id).first()
    if not row:
        return None
    if data.term is not None:
        row.term = data.term
    if data.category is not None:
        row.category = data.category
    if data.group_name is not None:
        row.group_name = data.group_name
    if data.definition is not None:
        row.definition = data.definition
    if data.formula is not None:
        row.formula = data.formula
    if data.condition is not None:
        row.condition = data.condition
    if data.synonyms is not None:
        row.synonyms_json = _j(data.synonyms)
    if data.table_mappings is not None:
        row.table_mappings_json = _j([m.model_dump() for m in data.table_mappings])
    if data.notes is not None:
        row.notes = data.notes
    if data.data_scope is not None:
        row.data_scope = data.data_scope
    if data.is_active is not None:
        row.is_active = data.is_active
    db.commit()
    db.refresh(row)
    return _term_to_schema(row)


def delete_term(db: Session, workspace_id: str, term_id: str) -> bool:
    row = db.query(OntologyTermModel).filter_by(workspace_id=workspace_id, id=term_id).first()
    if not row:
        return False
    db.delete(row)
    db.commit()
    return True


def delete_all_terms(db: Session, workspace_id: str) -> int:
    """Bulk-delete every ontology term in a workspace. Returns how many rows
    were deleted."""
    count = (
        db.query(OntologyTermModel)
        .filter_by(workspace_id=workspace_id)
        .delete(synchronize_session=False)
    )
    db.commit()
    return count


def toggle_term(db: Session, workspace_id: str, term_id: str) -> Optional[OntologyTermRead]:
    row = db.query(OntologyTermModel).filter_by(workspace_id=workspace_id, id=term_id).first()
    if not row:
        return None
    row.is_active = not row.is_active
    db.commit()
    db.refresh(row)
    return _term_to_schema(row)


# ── QueryExample ──────────────────────────────────────────────────────────────

def _example_to_schema(row: QueryExampleModel) -> QueryExampleRead:
    return QueryExampleRead(
        id=row.id,
        workspace_id=row.workspace_id,
        natural_language=row.natural_language,
        sql=row.sql_text,
        description=row.description,
        tags=_loads(row.tags_json),
        tables_involved=_loads(row.tables_involved_json),
        is_active=row.is_active,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def list_examples(db: Session, workspace_id: str) -> List[QueryExampleRead]:
    rows = db.query(QueryExampleModel).filter_by(workspace_id=workspace_id).all()
    return [_example_to_schema(r) for r in rows]


def get_example(db: Session, workspace_id: str, example_id: str) -> Optional[QueryExampleRead]:
    row = db.query(QueryExampleModel).filter_by(workspace_id=workspace_id, id=example_id).first()
    return _example_to_schema(row) if row else None


def create_example(db: Session, workspace_id: str, data: QueryExampleCreate) -> QueryExampleRead:
    row = QueryExampleModel(
        id=str(uuid.uuid4()),
        workspace_id=workspace_id,
        natural_language=data.natural_language,
        sql_text=data.sql,
        description=data.description,
        tags_json=_j(data.tags),
        tables_involved_json=_j(data.tables_involved),
        is_active=data.is_active,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return _example_to_schema(row)


def update_example(
    db: Session, workspace_id: str, example_id: str, data: QueryExampleUpdate
) -> Optional[QueryExampleRead]:
    row = db.query(QueryExampleModel).filter_by(workspace_id=workspace_id, id=example_id).first()
    if not row:
        return None
    if data.natural_language is not None:
        row.natural_language = data.natural_language
    if data.sql is not None:
        row.sql_text = data.sql
    if data.description is not None:
        row.description = data.description
    if data.tags is not None:
        row.tags_json = _j(data.tags)
    if data.tables_involved is not None:
        row.tables_involved_json = _j(data.tables_involved)
    if data.is_active is not None:
        row.is_active = data.is_active
    db.commit()
    db.refresh(row)
    return _example_to_schema(row)


def delete_example(db: Session, workspace_id: str, example_id: str) -> bool:
    row = db.query(QueryExampleModel).filter_by(workspace_id=workspace_id, id=example_id).first()
    if not row:
        return False
    db.delete(row)
    db.commit()
    return True


def toggle_example(db: Session, workspace_id: str, example_id: str) -> Optional[QueryExampleRead]:
    row = db.query(QueryExampleModel).filter_by(workspace_id=workspace_id, id=example_id).first()
    if not row:
        return None
    row.is_active = not row.is_active
    db.commit()
    db.refresh(row)
    return _example_to_schema(row)


# ── BusinessRule ──────────────────────────────────────────────────────────────

def _rule_to_schema(row: BusinessRuleModel) -> BusinessRuleRead:
    return BusinessRuleRead(
        id=row.id,
        workspace_id=row.workspace_id,
        rule=row.rule,
        rule_type=row.rule_type,
        applies_to=_loads(row.applies_to_json),
        data_scope=row.data_scope,
        is_active=row.is_active,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def list_rules(db: Session, workspace_id: str) -> List[BusinessRuleRead]:
    rows = db.query(BusinessRuleModel).filter_by(workspace_id=workspace_id).all()
    return [_rule_to_schema(r) for r in rows]


def get_rule(db: Session, workspace_id: str, rule_id: str) -> Optional[BusinessRuleRead]:
    row = db.query(BusinessRuleModel).filter_by(workspace_id=workspace_id, id=rule_id).first()
    return _rule_to_schema(row) if row else None


def create_rule(db: Session, workspace_id: str, data: BusinessRuleCreate) -> BusinessRuleRead:
    row = BusinessRuleModel(
        id=str(uuid.uuid4()),
        workspace_id=workspace_id,
        rule=data.rule,
        rule_type=data.rule_type,
        applies_to_json=_j(data.applies_to),
        data_scope=data.data_scope,
        is_active=data.is_active,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return _rule_to_schema(row)


def update_rule(
    db: Session, workspace_id: str, rule_id: str, data: BusinessRuleUpdate
) -> Optional[BusinessRuleRead]:
    row = db.query(BusinessRuleModel).filter_by(workspace_id=workspace_id, id=rule_id).first()
    if not row:
        return None
    if data.rule is not None:
        row.rule = data.rule
    if data.rule_type is not None:
        row.rule_type = data.rule_type
    if data.applies_to is not None:
        row.applies_to_json = _j(data.applies_to)
    if data.data_scope is not None:
        row.data_scope = data.data_scope
    if data.is_active is not None:
        row.is_active = data.is_active
    db.commit()
    db.refresh(row)
    return _rule_to_schema(row)


def delete_rule(db: Session, workspace_id: str, rule_id: str) -> bool:
    row = db.query(BusinessRuleModel).filter_by(workspace_id=workspace_id, id=rule_id).first()
    if not row:
        return False
    db.delete(row)
    db.commit()
    return True


def toggle_rule(db: Session, workspace_id: str, rule_id: str) -> Optional[BusinessRuleRead]:
    row = db.query(BusinessRuleModel).filter_by(workspace_id=workspace_id, id=rule_id).first()
    if not row:
        return None
    row.is_active = not row.is_active
    db.commit()
    db.refresh(row)
    return _rule_to_schema(row)


# ── TribalKnowledge ───────────────────────────────────────────────────────────

def _tribal_to_schema(row: TribalKnowledgeModel) -> TribalKnowledgeRead:
    return TribalKnowledgeRead(
        id=row.id,
        workspace_id=row.workspace_id,
        title=row.title,
        content=row.content,
        scope=row.scope,
        applies_to=_loads(row.applies_to_json),
        time_range=row.time_range,
        added_by=row.added_by,
        data_scope=row.data_scope,
        is_active=row.is_active,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def list_tribal(db: Session, workspace_id: str) -> List[TribalKnowledgeRead]:
    rows = db.query(TribalKnowledgeModel).filter_by(workspace_id=workspace_id).all()
    return [_tribal_to_schema(r) for r in rows]


def get_tribal(db: Session, workspace_id: str, tribal_id: str) -> Optional[TribalKnowledgeRead]:
    row = db.query(TribalKnowledgeModel).filter_by(workspace_id=workspace_id, id=tribal_id).first()
    return _tribal_to_schema(row) if row else None


def create_tribal(
    db: Session, workspace_id: str, data: TribalKnowledgeCreate
) -> TribalKnowledgeRead:
    row = TribalKnowledgeModel(
        id=str(uuid.uuid4()),
        workspace_id=workspace_id,
        title=data.title,
        content=data.content,
        scope=data.scope,
        applies_to_json=_j(data.applies_to),
        time_range=data.time_range,
        added_by=data.added_by,
        data_scope=data.data_scope,
        is_active=data.is_active,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return _tribal_to_schema(row)


def update_tribal(
    db: Session, workspace_id: str, tribal_id: str, data: TribalKnowledgeUpdate
) -> Optional[TribalKnowledgeRead]:
    row = db.query(TribalKnowledgeModel).filter_by(workspace_id=workspace_id, id=tribal_id).first()
    if not row:
        return None
    if data.title is not None:
        row.title = data.title
    if data.content is not None:
        row.content = data.content
    if data.scope is not None:
        row.scope = data.scope
    if data.applies_to is not None:
        row.applies_to_json = _j(data.applies_to)
    if data.time_range is not None:
        row.time_range = data.time_range
    if data.added_by is not None:
        row.added_by = data.added_by
    if data.data_scope is not None:
        row.data_scope = data.data_scope
    if data.is_active is not None:
        row.is_active = data.is_active
    db.commit()
    db.refresh(row)
    return _tribal_to_schema(row)


def delete_tribal(db: Session, workspace_id: str, tribal_id: str) -> bool:
    row = db.query(TribalKnowledgeModel).filter_by(workspace_id=workspace_id, id=tribal_id).first()
    if not row:
        return False
    db.delete(row)
    db.commit()
    return True


def toggle_tribal(db: Session, workspace_id: str, tribal_id: str) -> Optional[TribalKnowledgeRead]:
    row = db.query(TribalKnowledgeModel).filter_by(workspace_id=workspace_id, id=tribal_id).first()
    if not row:
        return None
    row.is_active = not row.is_active
    db.commit()
    db.refresh(row)
    return _tribal_to_schema(row)
