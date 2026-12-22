from datetime import datetime
from typing import Optional

from pydantic import BaseModel


class SearchableDimensionCreate(BaseModel):
    label: str
    table_name: str
    column_name: str
    key: Optional[str] = None  # auto-slugified from label if omitted


class SearchableDimensionUpdate(BaseModel):
    key: Optional[str] = None
    label: Optional[str] = None
    table_name: Optional[str] = None
    column_name: Optional[str] = None
    is_active: Optional[bool] = None


class SearchableDimensionRead(BaseModel):
    id: str
    workspace_id: str
    key: str
    label: str
    table_name: str
    column_name: str
    is_active: bool
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class SearchableDimensionPublic(BaseModel):
    """Public contract for GET /dimensions/searchable — no id/is_active/timestamps."""
    key: str
    label: str
    table_name: str
    column_name: str

    model_config = {"from_attributes": True}


class SearchableDimensionsResponse(BaseModel):
    dimensions: list[SearchableDimensionPublic]


class DimensionCandidate(BaseModel):
    table_name: str
    column_name: str
    data_type: str


class DimensionCandidatesResponse(BaseModel):
    candidates: list[DimensionCandidate]
