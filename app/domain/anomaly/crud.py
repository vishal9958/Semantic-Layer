"""
CRUD for anomaly_pipelines (auto-registered from code), anomaly_schedules, and anomaly_detections.
"""
import json
import logging
import uuid
from datetime import datetime
from typing import List, Optional

from sqlalchemy.orm import Session

from app.db.models.anomaly import AnomalyPipeline as AnomalyPipelineModel, AnomalySchedule as AnomalyScheduleModel, AnomalyDetection as AnomalyDetectionModel, AnomalySessionSummary as AnomalySessionSummaryModel
from app.domain.anomaly.schemas import AnomalyPipeline, AnomalySchedule, AnomalyFrequency, AnomalyGrainOptions, AnomalyDetection

logger = logging.getLogger(__name__)


def _loads(s, default):
    try:
        return json.loads(s) if s else default
    except Exception:
        return default


def _ts(dt) -> str:
    return dt.isoformat() if dt else datetime.utcnow().isoformat()


# ─── Pipeline CRUD ────────────────────────────────────────────────────────────

def pipeline_to_schema(row: AnomalyPipelineModel) -> AnomalyPipeline:
    grain = _loads(row.grain_options_json, {})
    return AnomalyPipeline(
        id=row.id,
        workspace_id=row.workspace_id,
        pipeline_key=row.pipeline_key,
        name=row.name,
        description=row.description,
        kpis=_loads(row.kpis_json, []),
        tables=_loads(row.tables_json, []),
        grain_options=AnomalyGrainOptions(**grain) if grain else AnomalyGrainOptions(),
        created_at=_ts(row.created_at),
        updated_at=_ts(row.updated_at),
    )


def list_pipelines(db: Session, workspace_id: str) -> List[AnomalyPipelineModel]:
    return (
        db.query(AnomalyPipelineModel)
        .filter(AnomalyPipelineModel.workspace_id == workspace_id)
        .order_by(AnomalyPipelineModel.created_at.desc())
        .all()
    )


def get_pipeline(db: Session, workspace_id: str, pipeline_id: str) -> Optional[AnomalyPipelineModel]:
    return db.query(AnomalyPipelineModel).filter(
        AnomalyPipelineModel.workspace_id == workspace_id,
        AnomalyPipelineModel.id == pipeline_id,
    ).first()


def get_pipeline_by_key(db: Session, workspace_id: str, pipeline_key: str) -> Optional[AnomalyPipelineModel]:
    return db.query(AnomalyPipelineModel).filter(
        AnomalyPipelineModel.workspace_id == workspace_id,
        AnomalyPipelineModel.pipeline_key == pipeline_key,
    ).first()


def upsert_pipeline_from_metadata(db: Session, workspace_id: str, pipeline_id: str, meta: dict) -> AnomalyPipelineModel:
    """
    Create or update an anomaly_pipeline row from a pipeline module's metadata() dict.
    Called by the attach endpoint — no user input involved.
    """
    existing = get_pipeline_by_key(db, workspace_id, meta["pipeline_key"])
    if existing:
        existing.name = meta.get("name", existing.name)
        existing.description = meta.get("description", existing.description)
        existing.kpis_json = json.dumps(meta.get("kpis", []))
        existing.tables_json = json.dumps(meta.get("tables", []))
        existing.grain_options_json = json.dumps(meta.get("grain_options", {}))
        db.commit()
        db.refresh(existing)
        return existing

    row = AnomalyPipelineModel(
        id=pipeline_id,
        workspace_id=workspace_id,
        pipeline_key=meta["pipeline_key"],
        name=meta.get("name", meta["pipeline_key"]),
        description=meta.get("description"),
        kpis_json=json.dumps(meta.get("kpis", [])),
        tables_json=json.dumps(meta.get("tables", [])),
        grain_options_json=json.dumps(meta.get("grain_options", {})),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def delete_pipeline(db: Session, workspace_id: str, pipeline_id: str) -> bool:
    deleted = db.query(AnomalyPipelineModel).filter(
        AnomalyPipelineModel.workspace_id == workspace_id,
        AnomalyPipelineModel.id == pipeline_id,
    ).delete()
    db.commit()
    return bool(deleted)


# ─── Schedule CRUD ────────────────────────────────────────────────────────────

def schedule_to_schema(row: AnomalyScheduleModel) -> AnomalySchedule:
    freq = _loads(row.frequency_json, {})
    return AnomalySchedule(
        id=row.id,
        workspace_id=row.workspace_id,
        name=row.name,
        description=row.description,
        pipeline_ids=_loads(row.pipeline_ids_json, []),
        selected_kpis=_loads(row.kpi_term_ids_json, []),
        selected_dimensions=_loads(row.dimensions_json, []),
        parameters=_loads(row.parameters_json, {}),
        frequency=AnomalyFrequency(**freq) if freq else AnomalyFrequency(),
        enabled=bool(row.enabled),
        status=row.status or "draft",
        last_run_at=row.last_run_at.isoformat() if row.last_run_at else None,
        next_run_at=row.next_run_at.isoformat() if row.next_run_at else None,
        created_at=_ts(row.created_at),
        updated_at=_ts(row.updated_at),
    )


def list_schedules(db: Session, workspace_id: str) -> List[AnomalyScheduleModel]:
    return (
        db.query(AnomalyScheduleModel)
        .filter(AnomalyScheduleModel.workspace_id == workspace_id)
        .order_by(AnomalyScheduleModel.created_at.desc())
        .all()
    )


def get_schedule(db: Session, workspace_id: str, schedule_id: str) -> Optional[AnomalyScheduleModel]:
    return db.query(AnomalyScheduleModel).filter(
        AnomalyScheduleModel.workspace_id == workspace_id,
        AnomalyScheduleModel.id == schedule_id,
    ).first()


def create_schedule(db: Session, workspace_id: str, schedule_id: str, **fields) -> AnomalyScheduleModel:
    row = AnomalyScheduleModel(
        id=schedule_id,
        workspace_id=workspace_id,
        name=fields.get("name"),
        description=fields.get("description"),
        pipeline_ids_json=json.dumps(fields.get("pipeline_ids") or []),
        kpi_term_ids_json=json.dumps(fields.get("selected_kpis") or []),
        dimensions_json=json.dumps(fields.get("selected_dimensions") or []),
        parameters_json=json.dumps(fields.get("parameters") or {}),
        frequency_json=json.dumps(fields.get("frequency") or {}),
        enabled=bool(fields.get("enabled", False)),
        status="scheduled" if fields.get("enabled") else "draft",
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def update_schedule(db: Session, workspace_id: str, schedule_id: str, **fields) -> Optional[AnomalyScheduleModel]:
    row = get_schedule(db, workspace_id, schedule_id)
    if not row:
        return None
    if fields.get("name") is not None:
        row.name = fields["name"]
    if fields.get("description") is not None:
        row.description = fields["description"]
    if fields.get("pipeline_ids") is not None:
        row.pipeline_ids_json = json.dumps(fields["pipeline_ids"])
    if fields.get("selected_kpis") is not None:
        row.kpi_term_ids_json = json.dumps(fields["selected_kpis"])
    if fields.get("selected_dimensions") is not None:
        row.dimensions_json = json.dumps(fields["selected_dimensions"])
    if fields.get("parameters") is not None:
        row.parameters_json = json.dumps(fields["parameters"])
    if fields.get("frequency") is not None:
        row.frequency_json = json.dumps(fields["frequency"])
    if fields.get("enabled") is not None:
        row.enabled = bool(fields["enabled"])
    if fields.get("status") is not None:
        row.status = fields["status"]
    db.commit()
    db.refresh(row)
    return row


def delete_schedule(db: Session, workspace_id: str, schedule_id: str) -> bool:
    deleted = db.query(AnomalyScheduleModel).filter(
        AnomalyScheduleModel.workspace_id == workspace_id,
        AnomalyScheduleModel.id == schedule_id,
    ).delete()
    db.commit()
    return bool(deleted)


# ─── Anomaly Detection output CRUD ────────────────────────────────────────────

def _normalize_cfo(raw: dict, workspace_id: str, pipeline_key: str, run_id: str, schedule_id: Optional[str]) -> dict:
    """Map a raw CFO anomaly dict to the unified anomaly_detections schema."""
    extra = {
        k: raw.get(k)
        for k in ("property_name", "fin_year", "month", "month_name", "qtr", "qtr_label", "date",
                  "deviation_lakhs", "series_mad_lakhs", "series_smad_lakhs")
        if raw.get(k) is not None
    }
    prop = raw.get("property_name", "")
    fin_year = raw.get("fin_year", "")
    period = raw.get("month_name") or raw.get("qtr") or raw.get("qtr_label") or ""
    parts = [str(p) for p in [prop, fin_year, period] if p and str(p) != "None"]
    segment_key = "|".join(parts)

    metric_name = raw.get("metric_name") or raw.get("kpi") or raw.get("PnL_Group")
    metric_label = raw.get("metric_label") or metric_name

    return {
        "workspace_id": workspace_id,
        "pipeline_key": pipeline_key,
        "run_id": run_id,
        "schedule_id": schedule_id,
        "anomaly_id": str(uuid.uuid4()),
        "metric_name": metric_name,
        "metric_label": metric_label,
        "metric_grain": raw.get("metric_grain") or raw.get("grain"),
        "segment_key": segment_key,
        "segment_label": prop,
        "observed_value": next((raw.get(k) for k in ("observed_value", "observed", "Closing_Balance") if raw.get(k) is not None), None),
        "expected_value": raw.get("expected_value") if raw.get("expected_value") is not None else raw.get("expected"),
        "deviation_abs": raw.get("deviation_abs"),
        "deviation_pct": raw.get("deviation_pct"),
        "deviation_score": raw.get("deviation_score") or raw.get("score"),
        "direction": raw.get("direction"),
        "severity": raw.get("severity"),
        "action": raw.get("action"),
        "reason": raw.get("reason"),
        "llm_recommendation": raw.get("llm_recommendation", ""),
        "method": raw.get("method", "stl_mad"),
        "baseline_window": str(raw.get("baseline_window", "")),
        "status": "new",
        "extra_json": json.dumps(extra),
    }


def _normalize_cmo(raw: dict, workspace_id: str, pipeline_key: str, run_id: str, schedule_id: Optional[str]) -> dict:
    """Map a raw CMO anomaly dict to the unified anomaly_detections schema."""
    extra = {
        k: raw.get(k)
        for k in ("stream", "segment_dim", "segment_value", "period_start", "period_end",
                  "event_summary", "business_context", "lower_bound", "upper_bound")
        if raw.get(k) is not None
    }
    stream = raw.get("stream", "")
    seg_dim = raw.get("segment_dim", "") or ""
    seg_val = raw.get("segment_value", "") or ""
    parts = [str(p) for p in [stream, seg_dim, seg_val] if p and str(p) != "None"]
    segment_key = "|".join(parts)

    metric_name = raw.get("metric_name") or raw.get("kpi")
    metric_label = raw.get("metric_label") or raw.get("kpi_label") or metric_name

    return {
        "workspace_id": workspace_id,
        "pipeline_key": pipeline_key,
        "run_id": run_id,
        "schedule_id": schedule_id,
        "anomaly_id": str(uuid.uuid4()),
        "metric_name": metric_name,
        "metric_label": metric_label,
        "metric_grain": raw.get("metric_grain") or raw.get("grain") or "weekly",
        "segment_key": segment_key,
        "segment_label": raw.get("segment_value") or raw.get("stream") or "",
        "observed_value": raw.get("observed_value") if raw.get("observed_value") is not None else raw.get("observed"),
        "expected_value": raw.get("expected_value") if raw.get("expected_value") is not None else raw.get("expected"),
        "deviation_abs": raw.get("deviation_abs"),
        "deviation_pct": raw.get("deviation_pct"),
        "deviation_score": raw.get("deviation_score") or raw.get("score"),
        "direction": raw.get("direction"),
        "severity": raw.get("severity"),
        "action": raw.get("action"),
        "reason": raw.get("reason"),
        "llm_recommendation": raw.get("llm_recommendation", ""),
        "method": raw.get("method", "stl_mad"),
        "baseline_window": str(raw.get("baseline_window", "")),
        "status": "new",
        "extra_json": json.dumps(extra),
    }


_NORMALIZERS = {
    "cfo_anomaly": _normalize_cfo,
    "cmo_anomaly": _normalize_cmo,
}


def normalize_anomaly(raw: dict, workspace_id: str, pipeline_key: str, run_id: str,
                       schedule_id: Optional[str] = None) -> dict:
    normalizer = _NORMALIZERS.get(pipeline_key)
    if normalizer:
        return normalizer(raw, workspace_id, pipeline_key, run_id, schedule_id)
    return {
        "workspace_id": workspace_id, "pipeline_key": pipeline_key, "run_id": run_id,
        "schedule_id": schedule_id, "anomaly_id": str(uuid.uuid4()),
        "metric_name": raw.get("kpi") or raw.get("metric_name"),
        "metric_label": raw.get("kpi_label"), "metric_grain": raw.get("grain"),
        "segment_key": raw.get("segment_key"), "segment_label": raw.get("segment_label"),
        "observed_value": raw.get("observed"), "expected_value": raw.get("expected"),
        "deviation_abs": raw.get("deviation_abs"), "deviation_pct": raw.get("deviation_pct"),
        "deviation_score": raw.get("deviation_score") or raw.get("score"),
        "direction": raw.get("direction"), "severity": raw.get("severity"),
        "action": raw.get("action"), "reason": raw.get("reason"),
        "llm_recommendation": raw.get("llm_recommendation", ""),
        "method": raw.get("method"), "baseline_window": str(raw.get("baseline_window", "")),
        "status": "new", "extra_json": json.dumps({}),
    }


def save_detections(db: Session, rows: List[dict]) -> List[AnomalyDetectionModel]:
    """Bulk-insert normalized anomaly dicts into anomaly_detections."""
    logger.info(f"[save_detections] saving {len(rows)} records")
    if rows:
        sample = rows[0]
        logger.info(
            f"[save_detections] SAMPLE RECORD ──────────────────────────\n"
            f"  pipeline_key      : {sample.get('pipeline_key')}\n"
            f"  metric_name       : {sample.get('metric_name')}\n"
            f"  segment_label     : {sample.get('segment_label')}\n"
            f"  observed_value    : {sample.get('observed_value')}\n"
            f"  expected_value    : {sample.get('expected_value')}\n"
            f"  deviation_pct     : {sample.get('deviation_pct')}\n"
            f"  severity          : {sample.get('severity')}\n"
            f"  action            : {sample.get('action')}\n"
            f"  reason            : {sample.get('reason')}\n"
            f"  llm_recommendation: {(sample.get('llm_recommendation') or '')[:120]}\n"
            f"────────────────────────────────────────────────────────────"
        )
    models = []
    def _f(v):
        return float(v) if v is not None else None

    now = datetime.utcnow()
    for r in rows:
        m = AnomalyDetectionModel(
            id=str(uuid.uuid4()),
            workspace_id=r["workspace_id"],
            pipeline_key=r["pipeline_key"],
            schedule_id=r.get("schedule_id"),
            run_id=r["run_id"],
            anomaly_id=r["anomaly_id"],
            detected_at=now,
            metric_name=r.get("metric_name"),
            metric_label=r.get("metric_label"),
            metric_grain=r.get("metric_grain"),
            segment_key=r.get("segment_key"),
            segment_label=r.get("segment_label"),
            observed_value=_f(r.get("observed_value")),
            expected_value=_f(r.get("expected_value")),
            deviation_abs=_f(r.get("deviation_abs")),
            deviation_pct=_f(r.get("deviation_pct")),
            deviation_score=_f(r.get("deviation_score")),
            direction=r.get("direction"),
            severity=r.get("severity"),
            action=r.get("action"),
            reason=r.get("reason"),
            llm_recommendation=r.get("llm_recommendation"),
            method=r.get("method"),
            baseline_window=r.get("baseline_window"),
            status=r.get("status", "new"),
            extra_json=r.get("extra_json", "{}"),
        )
        db.add(m)
        models.append(m)
    db.commit()
    return models


def detection_to_schema(row: AnomalyDetectionModel) -> AnomalyDetection:
    return AnomalyDetection(
        id=row.id,
        workspace_id=row.workspace_id,
        pipeline_key=row.pipeline_key,
        schedule_id=row.schedule_id,
        run_id=row.run_id,
        anomaly_id=row.anomaly_id,
        detected_at=row.detected_at.isoformat() if row.detected_at else None,
        metric_name=row.metric_name,
        metric_label=row.metric_label,
        metric_grain=row.metric_grain,
        segment_key=row.segment_key,
        segment_label=row.segment_label,
        observed_value=row.observed_value,
        expected_value=row.expected_value,
        deviation_abs=row.deviation_abs,
        deviation_pct=row.deviation_pct,
        deviation_score=row.deviation_score,
        direction=row.direction,
        severity=row.severity,
        action=row.action,
        reason=row.reason,
        llm_recommendation=row.llm_recommendation,
        method=row.method,
        baseline_window=row.baseline_window,
        status=row.status or "new",
        extra=_loads(row.extra_json, {}),
        created_at=row.created_at.isoformat() if row.created_at else None,
    )


def list_detections(
    db: Session,
    workspace_id: str,
    pipeline_key: Optional[str] = None,
    schedule_id: Optional[str] = None,
    run_id: Optional[str] = None,
    severity: Optional[str] = None,
    status: Optional[str] = None,
    limit: Optional[int] = 100,
    offset: int = 0,
) -> List[AnomalyDetectionModel]:
    q = db.query(AnomalyDetectionModel).filter(AnomalyDetectionModel.workspace_id == workspace_id)
    if pipeline_key:
        q = q.filter(AnomalyDetectionModel.pipeline_key == pipeline_key)
    if schedule_id:
        q = q.filter(AnomalyDetectionModel.schedule_id == schedule_id)
    if run_id:
        q = q.filter(AnomalyDetectionModel.run_id == run_id)
    if severity:
        q = q.filter(AnomalyDetectionModel.severity == severity)
    if status:
        q = q.filter(AnomalyDetectionModel.status == status)
    q = q.order_by(AnomalyDetectionModel.detected_at.desc()).offset(offset)
    if limit is not None:
        q = q.limit(limit)
    return q.all()


def get_detection(db: Session, workspace_id: str, detection_id: str) -> Optional[AnomalyDetectionModel]:
    return db.query(AnomalyDetectionModel).filter(
        AnomalyDetectionModel.workspace_id == workspace_id,
        AnomalyDetectionModel.id == detection_id,
    ).first()


def update_detection_status(db: Session, workspace_id: str, detection_id: str, status: str) -> Optional[AnomalyDetectionModel]:
    row = get_detection(db, workspace_id, detection_id)
    if not row:
        return None
    row.status = status
    db.commit()
    db.refresh(row)
    return row


def upsert_session_summary(db: Session, workspace_id: str) -> AnomalySessionSummaryModel:
    """
    Re-aggregate all anomaly_detections for a workspace and upsert one summary row.
    Called after every pipeline run so the insights endpoint never needs to scan raw rows.
    """
    rows = db.query(AnomalyDetectionModel).filter(
        AnomalyDetectionModel.workspace_id == workspace_id
    ).all()

    pipelines_set: set = set()
    kpis_set: set = set()
    segments_set: set = set()
    grains_set: set = set()
    time_hints_set: set = set()

    TIME_HINT_KEYS = {"fin_year", "period_start", "month_name", "qtr_label", "period_end"}

    for r in rows:
        if r.pipeline_key:
            pipelines_set.add(r.pipeline_key)
        if r.metric_name:
            kpis_set.add(r.metric_name)
        if r.segment_label:
            segments_set.add(r.segment_label)
        if r.metric_grain:
            grains_set.add(r.metric_grain)
        try:
            extra = json.loads(r.extra_json or "{}")
            for k, v in extra.items():
                if k in TIME_HINT_KEYS and v:
                    time_hints_set.add(str(v))
        except Exception:
            pass

    existing = db.query(AnomalySessionSummaryModel).filter(
        AnomalySessionSummaryModel.workspace_id == workspace_id
    ).first()

    if existing:
        existing.pipelines = json.dumps(sorted(pipelines_set))
        existing.kpis = json.dumps(sorted(kpis_set))
        existing.segments = json.dumps(sorted(segments_set))
        existing.grains = json.dumps(sorted(grains_set))
        existing.time_hints = json.dumps(sorted(time_hints_set))
        existing.total_count = len(rows)
        db.commit()
        db.refresh(existing)
        return existing

    row = AnomalySessionSummaryModel(
        id=str(uuid.uuid4()),
        workspace_id=workspace_id,
        pipelines=json.dumps(sorted(pipelines_set)),
        kpis=json.dumps(sorted(kpis_set)),
        segments=json.dumps(sorted(segments_set)),
        grains=json.dumps(sorted(grains_set)),
        time_hints=json.dumps(sorted(time_hints_set)),
        total_count=len(rows),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def get_session_summary(db: Session, workspace_id: str) -> Optional[AnomalySessionSummaryModel]:
    return db.query(AnomalySessionSummaryModel).filter(
        AnomalySessionSummaryModel.workspace_id == workspace_id
    ).first()
