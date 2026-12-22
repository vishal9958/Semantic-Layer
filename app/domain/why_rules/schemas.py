from datetime import datetime
from typing import Optional

from pydantic import BaseModel


class WhyRuleCreate(BaseModel):
    rule_name: str
    rule_description: str


class WhyRuleUpdate(BaseModel):
    rule_name: Optional[str] = None
    rule_description: Optional[str] = None


class WhyRuleRead(BaseModel):
    id: str
    workspace_id: str
    rule_name: str
    rule_description: str
    added_by: Optional[str] = None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}
