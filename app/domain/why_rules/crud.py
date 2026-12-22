import uuid
from typing import Optional

from sqlalchemy.orm import Session

from app.db.models.why_rules import WhyRule
from app.domain.why_rules.schemas import WhyRuleCreate, WhyRuleRead, WhyRuleUpdate


def list_why_rules(db: Session, workspace_id: str) -> list[WhyRuleRead]:
    rows = db.query(WhyRule).filter(WhyRule.workspace_id == workspace_id).all()
    return [WhyRuleRead.model_validate(r) for r in rows]


def get_why_rule(db: Session, workspace_id: str, rule_id: str) -> Optional[WhyRuleRead]:
    row = (
        db.query(WhyRule)
        .filter(WhyRule.workspace_id == workspace_id, WhyRule.id == rule_id)
        .first()
    )
    return WhyRuleRead.model_validate(row) if row else None


def create_why_rule(
    db: Session, workspace_id: str, data: WhyRuleCreate, added_by: Optional[str] = None
) -> WhyRuleRead:
    row = WhyRule(
        id=str(uuid.uuid4()),
        workspace_id=workspace_id,
        rule_name=data.rule_name,
        rule_description=data.rule_description,
        added_by=added_by,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return WhyRuleRead.model_validate(row)


def update_why_rule(
    db: Session, workspace_id: str, rule_id: str, data: WhyRuleUpdate
) -> Optional[WhyRuleRead]:
    row = (
        db.query(WhyRule)
        .filter(WhyRule.workspace_id == workspace_id, WhyRule.id == rule_id)
        .first()
    )
    if row is None:
        return None
    if data.rule_name is not None:
        row.rule_name = data.rule_name
    if data.rule_description is not None:
        row.rule_description = data.rule_description
    db.commit()
    db.refresh(row)
    return WhyRuleRead.model_validate(row)


def delete_why_rule(db: Session, workspace_id: str, rule_id: str) -> bool:
    row = (
        db.query(WhyRule)
        .filter(WhyRule.workspace_id == workspace_id, WhyRule.id == rule_id)
        .first()
    )
    if row is None:
        return False
    db.delete(row)
    db.commit()
    return True
