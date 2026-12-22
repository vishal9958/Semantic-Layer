import uuid
from datetime import datetime
from sqlalchemy import Boolean, DateTime, Float, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base


class AnomalyPipeline(Base):
    __tablename__ = "anomaly_pipelines"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    pipeline_key: Mapped[str] = mapped_column(String(255), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    kpis_json: Mapped[str] = mapped_column(Text, nullable=True, default="[]")
    tables_json: Mapped[str] = mapped_column(Text, nullable=True, default="[]")
    grain_options_json: Mapped[str] = mapped_column(Text, nullable=True, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())


class AnomalySchedule(Base):
    __tablename__ = "anomaly_schedules"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    pipeline_ids_json: Mapped[str] = mapped_column(Text, nullable=True, default="[]")
    kpi_term_ids_json: Mapped[str] = mapped_column(Text, nullable=True, default="[]")
    dimensions_json: Mapped[str] = mapped_column(Text, nullable=True, default="[]")
    parameters_json: Mapped[str] = mapped_column(Text, nullable=True, default="{}")
    frequency_json: Mapped[str] = mapped_column(Text, nullable=True, default="{}")
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(50), default="draft")
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())


class AnomalyDetection(Base):
    __tablename__ = "anomaly_detections"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    pipeline_key: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    schedule_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    run_id: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    anomaly_id: Mapped[str] = mapped_column(String(36), nullable=False)
    detected_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    metric_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    metric_label: Mapped[str | None] = mapped_column(String(255), nullable=True)
    metric_grain: Mapped[str | None] = mapped_column(String(50), nullable=True)
    segment_key: Mapped[str | None] = mapped_column(String(512), nullable=True)
    segment_label: Mapped[str | None] = mapped_column(Text, nullable=True)
    observed_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    expected_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    deviation_abs: Mapped[float | None] = mapped_column(Float, nullable=True)
    deviation_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    deviation_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    direction: Mapped[str | None] = mapped_column(String(20), nullable=True)
    severity: Mapped[str | None] = mapped_column(String(20), nullable=True)
    action: Mapped[str | None] = mapped_column(String(50), nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    llm_recommendation: Mapped[str | None] = mapped_column(Text, nullable=True)
    method: Mapped[str | None] = mapped_column(String(100), nullable=True)
    baseline_window: Mapped[str | None] = mapped_column(String(100), nullable=True)
    status: Mapped[str] = mapped_column(String(50), default="new")
    extra_json: Mapped[str] = mapped_column(Text, nullable=True, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class AnomalySessionSummary(Base):
    __tablename__ = "anomaly_session_summaries"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    workspace_id: Mapped[str] = mapped_column(String(36), unique=True, nullable=False, index=True)
    pipelines: Mapped[str] = mapped_column(Text, default="[]")
    kpis: Mapped[str] = mapped_column(Text, default="[]")
    segments: Mapped[str] = mapped_column(Text, default="[]")
    grains: Mapped[str] = mapped_column(Text, default="[]")
    time_hints: Mapped[str] = mapped_column(Text, default="[]")
    total_count: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())