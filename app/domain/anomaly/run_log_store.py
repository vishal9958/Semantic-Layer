"""
In-memory store for anomaly detection run progress logs.
Keyed by run_id. Entries are kept for RETENTION_MINUTES after completion,
then evicted on the next write to any run.
"""
import threading
from datetime import datetime, timedelta
from typing import Dict, List, Optional

RETENTION_MINUTES = 60

_lock = threading.Lock()

# run_id → RunState dict
_store: Dict[str, dict] = {}


def _evict_old():
    cutoff = datetime.utcnow() - timedelta(minutes=RETENTION_MINUTES)
    stale = [
        rid for rid, s in _store.items()
        if s.get("completed") and s.get("completed_at") and s["completed_at"] < cutoff
    ]
    for rid in stale:
        del _store[rid]


def init_run(run_id: str, session_id: str, pipelines: List[str]):
    with _lock:
        _evict_old()
        _store[run_id] = {
            "run_id": run_id,
            "session_id": session_id,
            "pipelines": pipelines,
            "status": "running",        # running | completed | failed
            "started_at": datetime.utcnow().isoformat() + "Z",
            "completed_at": None,
            "completed": False,
            "total_anomalies": 0,
            "logs": [],                 # [{ts, level, pipeline, message}]
        }


def append_log(run_id: str, message: str, level: str = "info", pipeline: Optional[str] = None):
    with _lock:
        state = _store.get(run_id)
        if state is None:
            return
        state["logs"].append({
            "ts": datetime.utcnow().isoformat() + "Z",
            "level": level,
            "pipeline": pipeline,
            "message": message,
        })


def set_anomaly_count(run_id: str, count: int):
    with _lock:
        state = _store.get(run_id)
        if state:
            state["total_anomalies"] = count


def complete_run(run_id: str, total_anomalies: int, status: str = "completed"):
    with _lock:
        state = _store.get(run_id)
        if state:
            state["status"] = status
            state["completed"] = True
            state["total_anomalies"] = total_anomalies
            state["completed_at"] = datetime.utcnow()
            state["logs"].append({
                "ts": datetime.utcnow().isoformat() + "Z",
                "level": "info",
                "pipeline": None,
                "message": f"Run finished — {total_anomalies} anomalies detected.",
            })


def get_run(run_id: str) -> Optional[dict]:
    with _lock:
        state = _store.get(run_id)
        if state is None:
            return None
        # Return a shallow copy with a logs snapshot (safe to serialise)
        return {
            "run_id": state["run_id"],
            "session_id": state["session_id"],
            "pipelines": state["pipelines"],
            "status": state["status"],
            "started_at": state["started_at"],
            "completed_at": state["completed_at"].isoformat() + "Z" if state["completed_at"] else None,
            "completed": state["completed"],
            "total_anomalies": state["total_anomalies"],
            "logs": list(state["logs"]),
        }
