"""
anomaly_router.py

All routes under /api/workspaces/{workspace_id}/anomaly.
Auth-gated via get_current_user. DB via get_db dependency.
"""
import asyncio
import logging
import uuid
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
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
from app.domain.anomaly.schemas import (
    CreateAnomalyScheduleRequest,
    RunNowRequest,
    UpdateAnomalyScheduleRequest,
)

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/workspaces/{workspace_id}/anomaly",
    tags=["Anomaly Detection"],
    dependencies=[Depends(require_workspace_viewer)],
)


# ─── Helpers ──────────────────────────────────────────────────────────────────

def _require_workspace(db: Session, workspace_id: str):
    from app.domain.workspace.crud import get_workspace
    ws = get_workspace(db, workspace_id)
    if not ws:
        raise HTTPException(status_code=404, detail="Workspace not found")
    return ws


# ─── Registry ─────────────────────────────────────────────────────────────────

@router.get("/registry")
async def list_pipeline_registry(
    workspace_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from app.pipelines.registry import pipeline_registry
    items = pipeline_registry.list()
    return {"pipelines": items, "count": len(items)}


@router.post("/registry/reload")
async def reload_pipeline_registry(
    workspace_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _role: str = Depends(require_workspace_editor),
):
    from app.pipelines.registry import pipeline_registry
    pipeline_registry.reload()
    return {"reloaded": True, "count": len(pipeline_registry.list())}


# ─── Attach / detach pipeline ─────────────────────────────────────────────────

@router.post("/attach/{pipeline_key}")
async def attach_pipeline(
    workspace_id: str,
    pipeline_key: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    _require_workspace(db, workspace_id)

    from app.pipelines.registry import pipeline_registry
    from app.domain.anomaly.crud import upsert_pipeline_from_metadata, pipeline_to_schema

    meta = pipeline_registry.get(pipeline_key)
    if not meta:
        raise HTTPException(
            status_code=404,
            detail=f"Pipeline '{pipeline_key}' not found in registry. "
                   f"Available: {[p['pipeline_key'] for p in pipeline_registry.list()]}",
        )

    row = upsert_pipeline_from_metadata(db, workspace_id, str(uuid.uuid4()), meta)
    return {"success": True, "pipeline": pipeline_to_schema(row).model_dump()}


# ─── Pipeline list / get / detach ─────────────────────────────────────────────

@router.get("/pipelines")
async def list_anomaly_pipelines(
    workspace_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from app.domain.anomaly.crud import list_pipelines, pipeline_to_schema
    rows = list_pipelines(db, workspace_id)
    items = [pipeline_to_schema(r).model_dump() for r in rows]
    return {"pipelines": items, "count": len(items)}


@router.get("/pipelines/{pipeline_id}")
async def get_anomaly_pipeline(
    workspace_id: str,
    pipeline_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from app.domain.anomaly.crud import get_pipeline, pipeline_to_schema
    row = get_pipeline(db, workspace_id, pipeline_id)
    if not row:
        raise HTTPException(status_code=404, detail="Pipeline not found")
    return pipeline_to_schema(row).model_dump()


@router.delete("/pipelines/{pipeline_id}")
async def detach_anomaly_pipeline(
    workspace_id: str,
    pipeline_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    from app.domain.anomaly.crud import delete_pipeline
    ok = delete_pipeline(db, workspace_id, pipeline_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Pipeline not found")
    return {"success": True, "pipeline_id": pipeline_id, "status": "detached"}


# ─── Form-schema ──────────────────────────────────────────────────────────────

@router.get("/form-schema")
async def anomaly_form_schema(
    workspace_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _require_workspace(db, workspace_id)
    from app.domain.anomaly.crud import list_pipelines, pipeline_to_schema
    pipeline_rows = list_pipelines(db, workspace_id)
    pipelines = [pipeline_to_schema(r).model_dump() for r in pipeline_rows]
    return {
        "workspace_id": workspace_id,
        "pipelines": pipelines,
        "frequency_options": [
            {"type": "daily",  "fields": ["time"]},
            {"type": "weekly", "fields": ["time", "days"]},
            {"type": "hourly", "fields": []},
            {"type": "manual", "fields": []},
        ],
    }


# ─── Schedules ────────────────────────────────────────────────────────────────

@router.get("/schedules")
async def list_anomaly_schedules(
    workspace_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from app.domain.anomaly.crud import list_schedules, schedule_to_schema
    rows = list_schedules(db, workspace_id)
    items = [schedule_to_schema(r).model_dump() for r in rows]
    return {"schedules": items, "count": len(items)}


@router.post("/schedules")
async def create_anomaly_schedule(
    workspace_id: str,
    req: CreateAnomalyScheduleRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    _require_workspace(db, workspace_id)
    if not req.name:
        raise HTTPException(status_code=422, detail="name is required")
    from app.domain.anomaly.crud import create_schedule, schedule_to_schema
    row = create_schedule(
        db, workspace_id, str(uuid.uuid4()),
        name=req.name,
        description=req.description,
        pipeline_ids=req.pipeline_ids,
        selected_kpis=req.selected_kpis,
        selected_dimensions=req.selected_dimensions,
        parameters=req.parameters,
        frequency=req.frequency.model_dump() if req.frequency else {},
        enabled=req.enabled,
    )
    return {"success": True, "schedule": schedule_to_schema(row).model_dump()}


@router.get("/schedules/{schedule_id}")
async def get_anomaly_schedule(
    workspace_id: str,
    schedule_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from app.domain.anomaly.crud import get_schedule, schedule_to_schema
    row = get_schedule(db, workspace_id, schedule_id)
    if not row:
        raise HTTPException(status_code=404, detail="Schedule not found")
    return schedule_to_schema(row).model_dump()


@router.put("/schedules/{schedule_id}")
async def update_anomaly_schedule(
    workspace_id: str,
    schedule_id: str,
    req: UpdateAnomalyScheduleRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    from app.domain.anomaly.crud import update_schedule, schedule_to_schema
    row = update_schedule(
        db, workspace_id, schedule_id,
        name=req.name,
        description=req.description,
        pipeline_ids=req.pipeline_ids,
        selected_kpis=req.selected_kpis,
        selected_dimensions=req.selected_dimensions,
        parameters=req.parameters,
        frequency=req.frequency.model_dump() if req.frequency is not None else None,
        enabled=req.enabled,
        status=req.status,
    )
    if not row:
        raise HTTPException(status_code=404, detail="Schedule not found")
    return {"success": True, "schedule": schedule_to_schema(row).model_dump()}


@router.delete("/schedules/{schedule_id}")
async def delete_anomaly_schedule(
    workspace_id: str,
    schedule_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _role: str = Depends(require_workspace_editor),
    _locked: None = Depends(require_workspace_unlocked),
):
    from app.domain.anomaly.crud import delete_schedule
    ok = delete_schedule(db, workspace_id, schedule_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Schedule not found")
    return {"success": True, "schedule_id": schedule_id, "status": "deleted"}


# ─── Notification helper ───────────────────────────────────────────────────────

async def _notify_pipeline_complete(
    workspace_id: str,
    pipeline_key: str,
    run_id: str,
    total_anomalies: int,
    severity_counts: dict,
    top_anomalies: list,
):
    try:
        from app.api.ws_router import broadcast_to_pipeline

        def _format_anomaly(a: dict) -> str:
            kpi = a.get("kpi") or a.get("metric_name") or a.get("kpi_label") or "Unknown KPI"
            severity = a.get("severity", "?")
            direction = a.get("direction", "")
            segment = a.get("segment_value") or a.get("property_name") or ""
            segment_dim = a.get("segment_dim") or ""
            observed = a.get("observed") or a.get("Closing_Balance")
            expected = a.get("expected")
            dev_pct = a.get("deviation_pct")
            reason = a.get("reason") or ""
            line = f"[{severity}] {kpi}"
            if segment:
                line += f" | {segment_dim + ': ' if segment_dim else ''}{segment}"
            if direction:
                line += f" | {direction.upper()}"
            if observed is not None:
                line += f" | observed: {round(observed, 2)}"
            if expected is not None:
                line += f" / expected: {round(expected, 2)}"
            if dev_pct is not None:
                line += f" ({'+' if dev_pct > 0 else ''}{round(dev_pct, 1)}%)"
            if reason:
                line += f"\n  → {reason}"
            return line

        top_lines = "\n".join(_format_anomaly(a) for a in top_anomalies[:5])
        remaining = total_anomalies - len(top_anomalies[:5])

        ai_summary = ""
        try:
            from app.core.config import settings
            from openai import AzureOpenAI
            client = AzureOpenAI(
                api_key=settings.azure_openai_api_key,
                api_version=settings.azure_openai_api_version,
                azure_endpoint=settings.azure_openai_endpoint,
            )
            prompt = (
                f"The following anomalies were detected by the {pipeline_key} pipeline:\n\n"
                f"{top_lines}\n"
                f"{'(+' + str(remaining) + ' more anomalies)' if remaining > 0 else ''}\n\n"
                "For each anomaly above, write one short actionable sentence telling the analyst "
                "exactly what to investigate or do. Be specific — name the KPI, segment, and direction. "
                "Do not summarise totals or counts. Start directly with the findings."
            )
            resp = client.chat.completions.create(
                model=settings.azure_openai_deployment_name,
                messages=[{"role": "user", "content": prompt}],
                max_tokens=300,
                temperature=0.3,
            )
            ai_summary = resp.choices[0].message.content.strip()
        except Exception as e:
            logger.warning(f"[signalr] AI summary generation failed (non-fatal): {e}")
            ai_summary = top_lines
            if remaining > 0:
                ai_summary += f"\n(+{remaining} more anomalies)"

        payload = {
            "type": "pipeline_complete",
            "workspace_id": workspace_id,
            "pipeline_key": pipeline_key,
            "run_id": run_id,
            "total_anomalies": total_anomalies,
            "severity_counts": severity_counts,
            "ai_summary": ai_summary,
            "status": "completed",
        }
        await broadcast_to_pipeline(pipeline_key, payload)
    except Exception as e:
        logger.warning(f"[notify] _notify_pipeline_complete failed (non-fatal): {e}")


# ─── Background pipeline executor ─────────────────────────────────────────────

def _execute_pipeline_run(
    workspace_id: str,
    pipeline_key: str,
    pipeline_db_id: str,
    selected_kpis: list,
    selected_dimensions: list,
    params: dict,
    schedule_id: Optional[str],
    run_id: str,
):
    """Runs one pipeline synchronously and persists results. Called in a background thread."""
    from app.pipelines.registry import pipeline_registry
    from app.domain.anomaly.crud import normalize_anomaly, save_detections
    from app.db.session import SessionLocal
    from app.domain.anomaly.run_log_store import append_log, complete_run, set_anomaly_count

    def log(msg: str, level: str = "info"):
        logger.info(f"[run-now/{pipeline_key}] {msg}")
        append_log(run_id, msg, level=level, pipeline=pipeline_key)

    mod = pipeline_registry.get_module(pipeline_key)
    if not mod:
        msg = f"Pipeline '{pipeline_key}' not found in registry"
        logger.error(f"[run-now] {msg}")
        append_log(run_id, msg, level="error", pipeline=pipeline_key)
        complete_run(run_id, 0, status="failed")
        return

    try:
        log("Starting pipeline...")
        log(f"KPIs: {selected_kpis or 'all'} | Dimensions: {selected_dimensions or 'all'}")
        result = mod.run(
            session_id=workspace_id,
            selected_kpis=selected_kpis,
            selected_dimensions=selected_dimensions,
            params=params,
        )
    except Exception as e:
        log(f"Pipeline failed: {e}", level="error")
        logger.error(f"[run-now] pipeline {pipeline_key} raised: {e}", exc_info=True)
        complete_run(run_id, 0, status="failed")
        return

    if result.get("error"):
        log(f"Pipeline error: {result['error']}", level="error")
        complete_run(run_id, 0, status="failed")
        return

    raw_anomalies = result.get("anomalies", [])
    summary = result.get("summary", {})
    log(f"Detection complete — {len(raw_anomalies)} anomaly(s) found")

    if summary.get("by_severity"):
        log(f"Severity breakdown: {', '.join(f'{k}: {v}' for k, v in summary['by_severity'].items())}")
    if summary.get("by_grain"):
        log(f"By grain: {', '.join(f'{k}: {v}' for k, v in summary['by_grain'].items())}")
    if summary.get("by_stream"):
        log(f"By stream: {', '.join(f'{k}: {v}' for k, v in summary['by_stream'].items())}")
    if summary.get("streams_run"):
        log(f"Streams processed: {', '.join(summary['streams_run'])}")

    set_anomaly_count(run_id, len(raw_anomalies))

    if not raw_anomalies:
        log("No anomalies detected — nothing to save")
        complete_run(run_id, 0)
        return

    log(f"Saving {len(raw_anomalies)} detection(s) to database...")
    normalized = [
        normalize_anomaly(a, workspace_id, pipeline_key, run_id, schedule_id)
        for a in raw_anomalies
    ]

    saved_count = 0
    db = SessionLocal()
    try:
        saved = save_detections(db, normalized)
        saved_count = len(saved)
        log(f"Saved {saved_count} detection(s) successfully")
        logger.info(f"[run-now] {pipeline_key} run={run_id}: saved {saved_count} detections")
        try:
            from app.domain.anomaly.crud import upsert_session_summary
            upsert_session_summary(db, workspace_id)
            log("Workspace anomaly summary updated")
        except Exception as e:
            logger.warning(f"[run-now] session summary update failed (non-fatal): {e}")
        complete_run(run_id, saved_count)
    except Exception as e:
        log(f"Failed to save detections: {e}", level="error")
        logger.error(f"[run-now] save failed: {e}", exc_info=True)
        complete_run(run_id, 0, status="failed")
        return
    finally:
        db.close()

    try:
        asyncio.run(_notify_pipeline_complete(
            workspace_id=workspace_id,
            pipeline_key=pipeline_key,
            run_id=run_id,
            total_anomalies=saved_count,
            severity_counts=summary.get("by_severity", {}),
            top_anomalies=raw_anomalies[:5],
        ))
        append_log(run_id, f"Notification sent to '{pipeline_key}' clients")
        logger.info(f"[run-now] Notification sent → pipeline: {pipeline_key}")
    except Exception as e:
        append_log(run_id, f"Notification failed (non-fatal): {e}", level="warning")
        logger.warning(f"[run-now] Notification failed (non-fatal): {e}")


# ─── Run-now ──────────────────────────────────────────────────────────────────

@router.post("/run-now")
async def run_now(
    workspace_id: str,
    req: RunNowRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _role: str = Depends(require_workspace_editor),
):
    from datetime import datetime
    from app.domain.anomaly.crud import get_pipeline, get_pipeline_by_key
    from app.domain.anomaly.run_log_store import init_run, append_log

    _require_workspace(db, workspace_id)
    if not req.pipeline_ids and not req.pipeline_keys:
        raise HTTPException(status_code=422, detail="pipeline_ids or pipeline_keys is required")

    run_id = datetime.now().strftime("%Y%m%d_%H%M%S")

    pipelines_to_run = []
    for pid in req.pipeline_ids:
        row = get_pipeline(db, workspace_id, pid)
        if not row:
            raise HTTPException(status_code=404, detail=f"Pipeline id '{pid}' not found in workspace")
        pipelines_to_run.append((row.pipeline_key, row.id))
    for pkey in req.pipeline_keys:
        row = get_pipeline_by_key(db, workspace_id, pkey)
        if not row:
            raise HTTPException(
                status_code=404,
                detail=f"Pipeline key '{pkey}' not attached to workspace. "
                       f"Call POST /anomaly/attach/{pkey} first.",
            )
        if (row.pipeline_key, row.id) not in pipelines_to_run:
            pipelines_to_run.append((row.pipeline_key, row.id))

    pipeline_keys = [pk for pk, _ in pipelines_to_run]
    init_run(run_id, workspace_id, pipeline_keys)
    append_log(run_id, f"Run initiated for {len(pipeline_keys)} pipeline(s): {', '.join(pipeline_keys)}")

    for pipeline_key, pipeline_db_id in pipelines_to_run:
        background_tasks.add_task(
            _execute_pipeline_run,
            workspace_id=workspace_id,
            pipeline_key=pipeline_key,
            pipeline_db_id=pipeline_db_id,
            selected_kpis=req.selected_kpis,
            selected_dimensions=req.selected_dimensions,
            params=req.parameters,
            schedule_id=None,
            run_id=run_id,
        )

    return {
        "success": True,
        "run_id": run_id,
        "pipelines": pipeline_keys,
        "message": (
            f"Detection started. "
            f"Poll GET /runs/{run_id}/status for live progress, "
            f"GET /detections?run_id={run_id} for results."
        ),
    }


@router.post("/schedules/{schedule_id}/run-now")
async def run_schedule_now(
    workspace_id: str,
    schedule_id: str,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _role: str = Depends(require_workspace_editor),
):
    import json
    from datetime import datetime
    from app.domain.anomaly.crud import get_schedule, get_pipeline
    from app.domain.anomaly.run_log_store import init_run, append_log

    _require_workspace(db, workspace_id)

    schedule = get_schedule(db, workspace_id, schedule_id)
    if not schedule:
        raise HTTPException(status_code=404, detail="Schedule not found")

    pipeline_ids = json.loads(schedule.pipeline_ids_json or "[]")
    selected_kpis = json.loads(schedule.kpi_term_ids_json or "[]")
    selected_dimensions = json.loads(schedule.dimensions_json or "[]")
    params = json.loads(schedule.parameters_json or "{}")
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S")

    pipelines_to_run = []
    for pid in pipeline_ids:
        row = get_pipeline(db, workspace_id, pid)
        if row:
            pipelines_to_run.append((row.pipeline_key, row.id))

    pipeline_keys = [pk for pk, _ in pipelines_to_run]
    init_run(run_id, workspace_id, pipeline_keys)
    append_log(run_id, f"Schedule '{schedule.name}' triggered manually — {len(pipeline_keys)} pipeline(s)")

    for pipeline_key, pipeline_db_id in pipelines_to_run:
        background_tasks.add_task(
            _execute_pipeline_run,
            workspace_id=workspace_id,
            pipeline_key=pipeline_key,
            pipeline_db_id=pipeline_db_id,
            selected_kpis=selected_kpis,
            selected_dimensions=selected_dimensions,
            params=params,
            schedule_id=schedule_id,
            run_id=run_id,
        )

    return {
        "success": True,
        "run_id": run_id,
        "schedule_id": schedule_id,
        "pipelines": pipeline_keys,
        "message": f"Schedule triggered immediately. Poll GET /runs/{run_id}/status for live progress.",
    }


# ─── Run status ───────────────────────────────────────────────────────────────

@router.get("/runs/{run_id}/status")
async def get_run_status(
    workspace_id: str,
    run_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from app.domain.anomaly.run_log_store import get_run
    state = get_run(run_id)
    if state is None:
        raise HTTPException(
            status_code=404,
            detail=f"Run '{run_id}' not found. Logs are kept for 60 minutes after completion.",
        )
    if state["session_id"] != workspace_id:
        raise HTTPException(status_code=403, detail="Run does not belong to this workspace")
    return state


# ─── Detection results ────────────────────────────────────────────────────────

@router.get("/detections")
async def list_detections(
    workspace_id: str,
    pipeline_key: Optional[str] = None,
    schedule_id: Optional[str] = None,
    run_id: Optional[str] = None,
    severity: Optional[str] = None,
    status: Optional[str] = None,
    limit: int = 100,
    offset: int = 0,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from app.domain.anomaly.crud import list_detections as _list, detection_to_schema
    effective_limit = None if limit == 0 else limit
    rows = _list(
        db, workspace_id,
        pipeline_key=pipeline_key, schedule_id=schedule_id,
        run_id=run_id, severity=severity, status=status,
        limit=effective_limit, offset=offset,
    )
    items = [detection_to_schema(r).model_dump() for r in rows]
    return {"detections": items, "count": len(items)}


@router.get("/detections/{detection_id}")
async def get_detection(
    workspace_id: str,
    detection_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from app.domain.anomaly.crud import get_detection as _get, detection_to_schema
    row = _get(db, workspace_id, detection_id)
    if not row:
        raise HTTPException(status_code=404, detail="Detection not found")
    return detection_to_schema(row).model_dump()


class DetectionStatusRequest(BaseModel):
    status: str  # new | reviewed | dismissed | actioned


@router.patch("/detections/{detection_id}/status")
async def update_detection_status(
    workspace_id: str,
    detection_id: str,
    req: DetectionStatusRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _role: str = Depends(require_workspace_editor),
):
    valid = ["new", "reviewed", "dismissed", "actioned"]
    if req.status not in valid:
        raise HTTPException(status_code=400, detail=f"Status must be one of: {valid}")
    from app.domain.anomaly.crud import update_detection_status as _update, detection_to_schema
    row = _update(db, workspace_id, detection_id, req.status)
    if not row:
        raise HTTPException(status_code=404, detail="Detection not found")
    return {"success": True, "detection": detection_to_schema(row).model_dump()}


@router.delete("/detections")
async def clear_detections(
    workspace_id: str,
    pipeline_key: Optional[str] = None,
    run_id: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _role: str = Depends(require_workspace_editor),
):
    from app.db.models.anomaly import AnomalyDetectionModel
    from app.domain.anomaly.crud import upsert_session_summary

    q = db.query(AnomalyDetectionModel).filter(
        AnomalyDetectionModel.session_id == workspace_id
    )
    if pipeline_key:
        q = q.filter(AnomalyDetectionModel.pipeline_key == pipeline_key)
    if run_id:
        q = q.filter(AnomalyDetectionModel.run_id == run_id)

    deleted = q.delete(synchronize_session=False)
    db.commit()

    try:
        upsert_session_summary(db, workspace_id)
    except Exception as e:
        logger.warning(f"[clear-detections] summary refresh failed (non-fatal): {e}")

    return {
        "success": True,
        "deleted": deleted,
        "workspace_id": workspace_id,
        "pipeline_key": pipeline_key,
        "run_id": run_id,
    }
