"""
Simple WebSocket endpoint for pipeline completion notifications.

One URL per pipeline — connect and wait:
  ws://<host>/api/ws/cmo_anomaly
  ws://<host>/api/ws/cfo_anomaly

When a pipeline run finishes, all connected clients on that pipeline_key
receive a JSON payload with the AI summary and severity counts.
No authentication, no negotiate, no group joining.
"""
import json
import logging
from typing import Dict, Set
from fastapi import APIRouter, WebSocket, WebSocketDisconnect

logger = logging.getLogger(__name__)

ws_router = APIRouter(tags=["WebSocket"])

# pipeline_key → set of active WebSocket connections
_connections: Dict[str, Set[WebSocket]] = {}


def get_connection_counts() -> dict:
    return {k: len(v) for k, v in _connections.items() if v}


async def broadcast_to_pipeline(pipeline_key: str, payload: dict):
    """Called by the pipeline runner when a run completes."""
    clients = list(_connections.get(pipeline_key, set()))
    if not clients:
        logger.info(f"[ws] No clients on '{pipeline_key}' — skipping broadcast")
        return

    msg = json.dumps(payload)
    disconnected = []
    for ws in clients:
        try:
            await ws.send_text(msg)
        except Exception:
            disconnected.append(ws)

    for ws in disconnected:
        _connections.get(pipeline_key, set()).discard(ws)

    logger.info(f"[ws] Sent to {len(clients) - len(disconnected)} client(s) on '{pipeline_key}'")


@ws_router.websocket("/ws/{pipeline_key}")
async def pipeline_ws(websocket: WebSocket, pipeline_key: str):
    """
    Connect to receive real-time notifications for a specific pipeline.

    Usage:
      Postman WebSocket: ws://localhost:8000/api/ws/cmo_anomaly
      JS: new WebSocket('ws://localhost:8000/api/ws/cmo_anomaly')
    """
    await websocket.accept()

    if pipeline_key not in _connections:
        _connections[pipeline_key] = set()
    _connections[pipeline_key].add(websocket)

    logger.info(f"[ws] Client connected to '{pipeline_key}' "
                f"(total: {len(_connections[pipeline_key])})")

    await websocket.send_text(json.dumps({
        "type": "connected",
        "pipeline_key": pipeline_key,
        "message": f"Watching '{pipeline_key}' — you'll receive a notification when a run completes.",
    }))

    try:
        while True:
            # Keep connection alive — client can send pings, we echo them
            data = await websocket.receive_text()
            if data == "ping":
                await websocket.send_text(json.dumps({"type": "pong"}))
    except WebSocketDisconnect:
        _connections[pipeline_key].discard(websocket)
        logger.info(f"[ws] Client disconnected from '{pipeline_key}' "
                    f"(remaining: {len(_connections[pipeline_key])})")


@ws_router.get("/ws/status")
async def ws_status():
    """Shows how many WebSocket clients are connected per pipeline."""
    return {"connections": get_connection_counts()}


# ── Static test payloads ─────────────────────────────────────────────────────

_TEST_PAYLOADS = {
    "cmo_anomaly": {
        "type": "pipeline_complete",
        "session_id": "test-session-001",
        "pipeline_key": "cmo_anomaly",
        "run_id": "test-run-cmo-20260624",
        "total_anomalies": 12,
        "severity_counts": {"critical": 2, "high": 4, "medium": 5, "low": 1},
        "ai_summary": (
            "Occupancy Rate at INOX Megaplex Mumbai dropped 18.3% below expectations "
            "to 41.2% this week, the steepest decline across all properties — review "
            "show scheduling and pricing strategy for weekend slots. "
            "Revenue Per Screen at PVR Phoenix Pune is spiking 22% above forecast at "
            "₹1.84L, driven by premium format (IMAX/4DX) uptake — consider expanding "
            "premium shows. Footfall at Cinepolis Ambience Delhi fell 14% below the "
            "seasonal baseline, coinciding with a competing event on the same weekend."
        ),
        "status": "completed",
    },
    "cfo_anomaly": {
        "type": "pipeline_complete",
        "session_id": "test-session-001",
        "pipeline_key": "cfo_anomaly",
        "run_id": "test-run-cfo-20260624",
        "total_anomalies": 18,
        "severity_counts": {"critical": 3, "high": 7, "medium": 6, "low": 2},
        "ai_summary": (
            "EBITDA at PVR ICON Oberoi Goregaon Mumbai dropped 10.1% below expectations "
            "to ₹42.5M in 2025-26, continuing a sharp decline from ₹70.5M last year — "
            "the finance team should immediately review operating expenses and COGS to "
            "identify margin pressure drivers. "
            "Revenue at INOX Leisure Nariman Point is 8.7% below forecast at ₹31.2M, "
            "with F&B contribution falling disproportionately — investigate pricing and "
            "combo uptake. "
            "Finance Cost at PVR ECX exceeded budget by 23% at ₹6.8M — flag for CFO "
            "review and check for any unplanned debt drawdowns."
        ),
        "status": "completed",
    },
}


@ws_router.post("/ws/test/{pipeline_key}")
async def ws_test_broadcast(pipeline_key: str):
    """
    Broadcast a static test payload to all clients connected to this pipeline.
    Use this to test the UI notification flow without running a real pipeline.

    Steps:
      1. Connect Postman / browser to  ws://<host>/api/ws/cmo_anomaly
      2. POST to                        /api/ws/test/cmo_anomaly
      3. The connected client receives the pipeline_complete event instantly

    Supported pipeline keys: cmo_anomaly, cfo_anomaly
    """
    payload = _TEST_PAYLOADS.get(pipeline_key)
    if not payload:
        available = list(_TEST_PAYLOADS.keys())
        return {
            "error": f"No test payload for '{pipeline_key}'",
            "available": available,
        }

    clients_before = len(_connections.get(pipeline_key, set()))
    await broadcast_to_pipeline(pipeline_key, payload)

    return {
        "broadcast": "ok",
        "pipeline_key": pipeline_key,
        "clients_reached": clients_before,
        "payload_preview": {
            "total_anomalies": payload["total_anomalies"],
            "severity_counts": payload["severity_counts"],
            "ai_summary": payload["ai_summary"][:120] + "…",
        },
    }
