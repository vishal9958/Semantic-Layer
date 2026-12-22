"""
anomaly_insights_router.py

POST /api/workspaces/{workspace_id}/anomaly/insights

Standalone endpoint — no dependency on ontology, NL-to-SQL engine, or Azure Search.
Takes a user query + workspace_id, checks the pre-built session anomaly summary,
decides if the query is relevant, then filters and returns matching anomaly rows.

Flow:
  1. Fetch anomaly_session_summaries row  →  no row = not relevant (no LLM call)
  2. LLM: given summary + query, is this relevant? If yes, what filters?
  3. Load anomaly_detections, apply Python filters
  4. LLM: produce one-paragraph insight_summary for the returned rows
"""
import json
import re
import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, get_db, require_workspace_viewer
from app.db.models.user import User

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/workspaces/{workspace_id}/anomaly",
    tags=["Anomaly Detection"],
    dependencies=[Depends(require_workspace_viewer)],
)


# ─── Request schema ───────────────────────────────────────────────────────────

class InsightsRequest(BaseModel):
    question: str
    limit: int = 10


# ─── LLM helpers ──────────────────────────────────────────────────────────────

def _get_llm():
    from app.llm.orchestrator import build_llm
    return build_llm()


def _llm_relevance_and_filters(question: str, summary: dict, llm) -> dict:
    """
    Ask the LLM if the query is relevant to the workspace's anomaly data.
    If relevant, return the filters to apply.
    """
    kpis_display = summary['kpis'] if summary['kpis'] else "(not yet indexed — do not reject based on this alone)"

    prompt = f"""You are checking whether a user query should surface specific anomaly detections.

Available anomaly data for this workspace:
- Pipelines: {summary['pipelines']}
- KPIs / metrics: {kpis_display}
- Segments / dimensions (exact values in data): {summary['segments']}
- Time grains: {summary['grains']}
- Time periods in data: {summary['time_hints']}
- Total anomalies stored: {summary['total_count']}

User query: "{question}"

Apply these strict rules:

SEGMENT RULE (most important):
- If the user did NOT mention any specific segment, location, property, theatre, or stream name → set segments_mentioned=false. No results should be shown (data is at segment level, there are no generic rollups).
- If the user DID mention a specific segment → set segments_mentioned=true and put it in segments[].
  - If that segment does NOT exist in the available segments list above → set relevant=false with reason "segment not found in anomaly data".
  - If it DOES exist → set relevant=true and include it in segments[].

TIME RULE:
- If the user did NOT mention any time period → set time_mentioned=false. Do NOT apply any time filter.
- If the user DID mention a time period → set time_mentioned=true and put keywords in time_hints[].
  - If those time hints do NOT match any time period in the available data → set relevant=false with reason "time period not in anomaly data".

KPI RULE:
- Extract KPI names mentioned (EBITDA, Revenue, PAT, etc.) into kpis[].
- If KPIs list is empty or unknown, do not reject on this basis alone.

DOMAIN RULE:
- Only reject on domain mismatch if query is clearly about a completely different pipeline (e.g. CMO customer streams vs CFO P&L only workspace).

Return ONLY valid JSON, no markdown:
{{
  "relevant": true or false,
  "not_relevant_reason": "explanation if not relevant, else null",
  "segments_mentioned": true or false,
  "time_mentioned": true or false,
  "filters": {{
    "kpis": [],
    "segments": [],
    "grains": [],
    "time_hints": []
  }}
}}"""

    try:
        from langchain_core.messages import HumanMessage
        response = llm.invoke([HumanMessage(content=prompt)])
        raw = response.content.strip()
        if raw.startswith("```"):
            raw = raw.split("```")[1]
            if raw.startswith("json"):
                raw = raw[4:]
        return json.loads(raw.strip())
    except Exception as e:
        logger.warning(f"[insights] LLM relevance call failed: {e}")
        return None


def _llm_insight_summary(question: str, rows: List[dict], llm) -> Optional[str]:
    """Generate a short paragraph summarising why the returned anomalies matter for the query."""
    compact = "\n".join(
        f"- {r['metric_name']} | {r['metric_grain']} | {r['segment_label']} | "
        f"{r['direction']} | {r['severity']} | {r['deviation_pct']}% deviation"
        for r in rows[:10]
    )
    prompt = f"""User asked: "{question}"

These anomalies were found to be relevant:
{compact}

Write a concise 2-3 sentence business insight summarising what these anomalies mean in the context of the user's query. Be specific — mention the KPI, segment, and time period. Do not use bullet points."""

    try:
        from langchain_core.messages import HumanMessage
        response = llm.invoke([HumanMessage(content=prompt)])
        return response.content.strip()
    except Exception as e:
        logger.warning(f"[insights] insight summary LLM call failed: {e}")
        return None


# ─── Python filtering ─────────────────────────────────────────────────────────

def _expand_time_hints(hints: List[str]) -> List[str]:
    """
    Expand user time hints to cover common fiscal year notation variants.
    e.g. "fy 26", "FY26", "2026" all produce the token "26" which matches "2025-26" in data.
    """
    expanded = set()
    for h in hints:
        h_norm = h.lower().strip()
        expanded.add(h_norm)
        expanded.add(h_norm.replace(" ", ""))
        for d in re.findall(r'\d+', h_norm):
            expanded.add(d)
            if len(d) == 4:
                expanded.add(d[2:])
                expanded.add(d[2:4])
            if len(d) == 2:
                expanded.add(f"fy{d}")
    return list(expanded)


def _build_extra_time_str(extra_json_str: Optional[str], detected_at: Any) -> str:
    """
    Build a normalised search string from extra_json + detected_at.
    Adds FY short-form variants so "26" matches "2025-26".
    """
    try:
        extra = json.loads(extra_json_str or "{}")
        parts = [str(v).lower() for v in extra.values() if v is not None]
        base = " ".join(parts)
        for key in ("fin_year", "period_start", "period_end"):
            val = extra.get(key, "")
            if val:
                for d in re.findall(r'\d+', str(val)):
                    base += f" {d}"
                    if len(d) == 2:
                        base += f" fy{d}"
    except Exception:
        base = ""
    if detected_at:
        base += f" {detected_at.year}"
    return base.lower()


def _apply_filters(rows: List[Any], filters: dict, limit: int) -> List[Any]:
    kpis = [k.lower() for k in (filters.get("kpis") or [])]
    segments = [s.lower() for s in (filters.get("segments") or [])]
    grains = [g.lower() for g in (filters.get("grains") or [])]
    raw_time_hints = [t.lower() for t in (filters.get("time_hints") or [])]
    time_hints = _expand_time_hints(raw_time_hints) if raw_time_hints else []

    matched = []
    for row in rows:
        metric = (row.metric_name or "").lower()
        seg = (row.segment_label or "").lower()
        grain = (row.metric_grain or "").lower()

        if kpis and not any(k in metric or metric in k for k in kpis):
            continue
        if segments and not any(s in seg or seg in s for s in segments):
            continue
        if grains and grain not in grains:
            continue
        if time_hints:
            extra_str = _build_extra_time_str(row.extra_json, row.detected_at)
            if not any(t in extra_str for t in time_hints):
                continue

        matched.append(row)

    matched.sort(key=lambda r: (r.deviation_score or 0), reverse=True)
    return matched[:limit]


def _row_to_dict(row: Any) -> dict:
    return {
        "id": row.id,
        "pipeline_key": row.pipeline_key,
        "run_id": row.run_id,
        "schedule_id": row.schedule_id,
        "metric_name": row.metric_name,
        "metric_label": row.metric_label,
        "metric_grain": row.metric_grain,
        "segment_key": row.segment_key,
        "segment_label": row.segment_label,
        "observed_value": row.observed_value,
        "expected_value": row.expected_value,
        "deviation_abs": row.deviation_abs,
        "deviation_pct": row.deviation_pct,
        "deviation_score": row.deviation_score,
        "direction": row.direction,
        "severity": row.severity,
        "action": row.action,
        "reason": row.reason,
        "llm_recommendation": row.llm_recommendation,
        "status": row.status,
        "extra": json.loads(row.extra_json or "{}"),
        "detected_at": row.detected_at.isoformat() if row.detected_at else None,
    }


def _summary_to_dict(s: Any) -> dict:
    return {
        "pipelines": json.loads(s.pipelines or "[]"),
        "kpis": json.loads(s.kpis or "[]"),
        "segments": json.loads(s.segments or "[]"),
        "grains": json.loads(s.grains or "[]"),
        "time_hints": json.loads(s.time_hints or "[]"),
        "total_count": s.total_count or 0,
    }


# ─── Endpoint ─────────────────────────────────────────────────────────────────

@router.post("/insights")
async def anomaly_insights(
    workspace_id: str,
    req: InsightsRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Given a user query, return only the anomaly detections that are relevant to it.

    Step 1 — check pre-built workspace summary (no LLM call if no data exists).
    Step 2 — LLM decides relevance + filter spec.
    Step 3 — Python-filter loaded anomaly rows, return ranked results + insight summary.
    """
    from app.db.models.anomaly import AnomalyDetection
    from app.domain.anomaly.crud import get_session_summary

    # ── Step 1: fetch pre-built summary ───────────────────────────────────
    summary_row = get_session_summary(db, workspace_id)
    if not summary_row or (summary_row.total_count or 0) == 0:
        return {
            "relevant": False,
            "not_relevant_reason": "No anomaly data exists for this workspace yet. Run a detection pipeline first.",
            "relevant_anomalies": [],
            "workspace_summary": None,
            "total_in_workspace": 0,
            "after_filter": 0,
        }

    summary = _summary_to_dict(summary_row)

    # ── Step 2: LLM relevance gate ────────────────────────────────────────
    llm = _get_llm()
    llm_result = _llm_relevance_and_filters(req.question, summary, llm)

    if llm_result is None:
        fallback_rows = (
            db.query(AnomalyDetection)
            .filter(AnomalyDetection.workspace_id == workspace_id)
            .order_by(AnomalyDetection.deviation_score.desc())
            .limit(req.limit)
            .all()
        )
        return {
            "relevant": True,
            "llm_filtered": False,
            "insight_summary": None,
            "relevant_anomalies": [_row_to_dict(r) for r in fallback_rows],
            "workspace_summary": summary,
            "total_in_workspace": summary["total_count"],
            "after_filter": len(fallback_rows),
            "applied_filters": {},
        }

    if not llm_result.get("relevant", False):
        return {
            "relevant": False,
            "not_relevant_reason": llm_result.get("not_relevant_reason", "Query does not match available anomaly data."),
            "relevant_anomalies": [],
            "workspace_summary": summary,
            "total_in_workspace": summary["total_count"],
            "after_filter": 0,
            "applied_filters": llm_result.get("filters", {}),
        }

    if not llm_result.get("segments_mentioned", True):
        return {
            "relevant": False,
            "not_relevant_reason": (
                "Query does not specify a segment (theatre, property, stream, etc.). "
                "Anomaly data is stored at the segment level — please ask about a specific "
                f"segment such as: {', '.join(summary['segments'][:3])}..."
            ),
            "relevant_anomalies": [],
            "workspace_summary": summary,
            "total_in_workspace": summary["total_count"],
            "after_filter": 0,
            "applied_filters": llm_result.get("filters", {}),
        }

    filters = llm_result.get("filters", {})
    if not llm_result.get("time_mentioned", True):
        filters["time_hints"] = []

    # ── Step 3: load + Python-filter anomaly rows ─────────────────────────
    all_rows = (
        db.query(AnomalyDetection)
        .filter(AnomalyDetection.workspace_id == workspace_id)
        .all()
    )

    filtered = _apply_filters(all_rows, filters, req.limit)

    if not filtered:
        return {
            "relevant": True,
            "insight_summary": None,
            "not_relevant_reason": "Anomalies exist but none matched the specific KPI/segment/time filters.",
            "relevant_anomalies": [],
            "workspace_summary": summary,
            "total_in_workspace": len(all_rows),
            "after_filter": 0,
            "applied_filters": filters,
            "llm_filtered": True,
        }

    result_dicts = [_row_to_dict(r) for r in filtered]

    # ── Step 4: LLM insight summary ───────────────────────────────────────
    insight_summary = _llm_insight_summary(req.question, result_dicts, llm)

    return {
        "relevant": True,
        "insight_summary": insight_summary,
        "relevant_anomalies": result_dicts,
        "workspace_summary": summary,
        "total_in_workspace": len(all_rows),
        "after_filter": len(result_dicts),
        "applied_filters": filters,
        "llm_filtered": True,
    }
