from typing import Any, Dict, List, Optional
from pydantic import BaseModel


class AnomalyGrainOptions(BaseModel):
    monthly: bool = True
    quarterly: bool = True
    yearly: bool = True
    weekly: bool = True


class AnomalyFrequency(BaseModel):
    type: str = "manual"
    time: Optional[str] = None
    days: List[str] = []


class AnomalyPipeline(BaseModel):
    id: str
    workspace_id: str
    pipeline_key: str
    name: str
    description: Optional[str] = None
    kpis: List[Any] = []
    tables: List[Any] = []
    grain_options: AnomalyGrainOptions = AnomalyGrainOptions()
    created_at: str
    updated_at: str


class AnomalySchedule(BaseModel):
    id: str
    workspace_id: str
    name: Optional[str] = None
    description: Optional[str] = None
    pipeline_ids: List[str] = []
    selected_kpis: List[str] = []
    selected_dimensions: List[str] = []
    parameters: Dict[str, Any] = {}
    frequency: AnomalyFrequency = AnomalyFrequency()
    enabled: bool = False
    status: str = "draft"
    last_run_at: Optional[str] = None
    next_run_at: Optional[str] = None
    created_at: str
    updated_at: str


class AnomalyDetection(BaseModel):
    id: str
    workspace_id: str
    pipeline_key: str
    schedule_id: Optional[str] = None
    run_id: str
    anomaly_id: str
    detected_at: Optional[str] = None
    metric_name: Optional[str] = None
    metric_label: Optional[str] = None
    metric_grain: Optional[str] = None
    segment_key: Optional[str] = None
    segment_label: Optional[str] = None
    observed_value: Optional[float] = None
    expected_value: Optional[float] = None
    deviation_abs: Optional[float] = None
    deviation_pct: Optional[float] = None
    deviation_score: Optional[float] = None
    direction: Optional[str] = None
    severity: Optional[str] = None
    action: Optional[str] = None
    reason: Optional[str] = None
    llm_recommendation: Optional[str] = None
    method: Optional[str] = None
    baseline_window: Optional[str] = None
    status: str = "new"
    extra: Dict[str, Any] = {}
    created_at: Optional[str] = None


class CreateAnomalyScheduleRequest(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    pipeline_ids: List[str] = []
    selected_kpis: List[str] = []
    selected_dimensions: List[str] = []
    parameters: Dict[str, Any] = {}
    frequency: AnomalyFrequency = AnomalyFrequency()
    enabled: bool = False


class UpdateAnomalyScheduleRequest(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    pipeline_ids: Optional[List[str]] = None
    selected_kpis: Optional[List[str]] = None
    selected_dimensions: Optional[List[str]] = None
    parameters: Optional[Dict[str, Any]] = None
    frequency: Optional[AnomalyFrequency] = None
    enabled: Optional[bool] = None
    status: Optional[str] = None


class RunNowRequest(BaseModel):
    pipeline_ids: List[str] = []
    pipeline_keys: List[str] = []
    selected_kpis: List[str] = []
    selected_dimensions: List[str] = []
    parameters: Dict[str, Any] = {}
