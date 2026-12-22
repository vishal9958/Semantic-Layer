"""
CFO Anomaly Detection Pipeline — Registry Wrapper

Wraps the bespoke CFO pipeline (cfo_pipeline.py) for the SI registry.
- DB: cfo-data (Azure SQL, credentials from anomaly_detection/.env)
- Table: convtbl_VW_fdb_trial_bal_summarised (hardcoded)
- Detection: P&L Group x Property, monthly / quarterly / yearly grains
- Session: 095286a4-e89d-4361-8261-5427e90d77fb
"""
import os
import sys
import logging
from datetime import datetime
from typing import Any, Dict, List

logger = logging.getLogger(__name__)

# ── Path bootstrap — must happen before any cfo_pipeline import ────────────────
_PIPELINE_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
    "anomaly_detection"
)
if _PIPELINE_DIR not in sys.path:
    sys.path.insert(0, _PIPELINE_DIR)

# Load .env so shared/db.py picks up DB_SERVER, DB_USERNAME, DB_PASSWORD, CFO_* vars
from dotenv import load_dotenv
load_dotenv(os.path.join(_PIPELINE_DIR, ".env"), override=False)


# ─── Session credential helper ────────────────────────────────────────────────

def _get_session_creds(workspace_id: str):
    """
    Look up the workspace's saved source connection and return server/user/password.
    The pipeline's own DB name (cfo-data) is hardcoded — only server-level creds come
    from the workspace so the same Azure SQL server can host multiple databases.
    Returns None if no connection is saved (falls back to .env).
    """
    try:
        from app.db.session import SessionLocal
        from app.domain.workspace.crud import list_sources
        from app.domain.connection.crud import get_connection_by_workspace_source
        db = SessionLocal()
        try:
            sources = list_sources(db, workspace_id)
            structured = next((s for s in sources if s.source_type == "structured"), None)
            if not structured or not structured.id:
                return None
            conn = get_connection_by_workspace_source(db, structured.id)
            if not conn:
                return None
            server = f"{conn.host},{conn.port}" if conn.port else conn.host
            return {"server": server, "username": conn.username, "password": conn.password}
        finally:
            db.close()
    except Exception as e:
        logger.warning(f"[cfo_anomaly] _get_session_creds failed: {e}")
        return None


# ─── REQUIRED: metadata ───────────────────────────────────────────────────────

def metadata() -> dict:
    return {
        "pipeline_key": "cfo_anomaly",
        "name": "CFO P&L Anomaly Detector",
        "description": (
            "Detects anomalies in P&L trial balance (Closing Balance) "
            "for each PnL Group per property across monthly, quarterly, and yearly grains. "
            "DB: cfo-data / convtbl_VW_fdb_trial_bal_summarised"
        ),
        "version": "1.0",
        "kpis": [
            # Revenue lines
            "Revenue", "Sale of Tickets", "Sale of F&B", "Ad Income",
            "Other operating revenues", "Other Income", "Revenue from Operations",
            # Cost lines
            "Cost", "Cost of Goods Sold", "COGS", "Film Hire Charges",
            "Employee Cost", "Others Operating Expenses", "Operating Expenses",
            "Finance Cost", "Depreciation", "Administrative Expenses",
            # Margin lines
            "EBITDA", "PAT", "PBT", "EBIT",
            "Gross Profit", "Net Profit", "Operating Profit",
        ],
        "tables": [
            "convtbl_VW_fdb_trial_bal_summarised",   # DB: cfo-data
        ],
        "grain_options": {
            # dimensions = property filter (empty list = all properties)
            "dimensions": ["property"],
            "time_grains": ["monthly", "quarterly", "yearly"],
        },
    }


# ─── REQUIRED: run ────────────────────────────────────────────────────────────

def run(
    session_id: str,
    selected_kpis: List[str],
    selected_dimensions: List[str],  # list of MIS_Location_Name values; empty = all
    params: Dict[str, Any],
) -> dict:
    """
    Run the CFO anomaly detection pipeline.

    Args:
        session_id:          SI session (used for output path + logging only)
        selected_kpis:       Subset of PnL groups to check; empty = all
        selected_dimensions: Property names to filter (MIS_Location_Name); empty = all
        params:              time_grains (list), no_llm (bool)
    """
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    logger.info(f"[cfo_anomaly] run={run_id} session={session_id} "
                f"kpis={selected_kpis} dims={selected_dimensions}")

    # Override output dir to write into the backend's anomaly_results folder
    output_dir = os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
        "anomaly_results", "cfo"
    )
    os.makedirs(output_dir, exist_ok=True)

    try:
        import anomaly_detection.cfo_pipeline as _cfo
        # Grab shared.db from sys.modules — cfo_pipeline already registered it via its own import
        _db = sys.modules["shared.db"]

        _cfo.OUTPUT_DIR = output_dir

        # Inject session DB credentials (thread-safe — other threads unaffected)
        creds = _get_session_creds(session_id)
        if creds:
            _db.set_credentials(creds["server"], creds["username"], creds["password"])
            logger.info(f"[cfo_anomaly] Using session creds: server={creds['server']}")
        else:
            logger.info("[cfo_anomaly] No session creds found — falling back to .env")

        properties_filter = selected_dimensions if selected_dimensions else None

        logger.info(f"[cfo_anomaly] Loading data (properties={properties_filter})...")
        df = _cfo.load_data(properties=properties_filter)

        # Filter PnL groups if specific KPIs requested
        if selected_kpis:
            before = len(df)
            df = df[df["PnL_Group"].isin(selected_kpis)]
            logger.info(f"[cfo_anomaly] KPI filter: {before} → {len(df)} rows")

        logger.info("[cfo_anomaly] Aggregating...")
        monthly, quarterly, yearly = _cfo.aggregate(df)

        # Respect selected time grains — default to all three
        all_grains = {"monthly": monthly, "quarterly": quarterly, "yearly": yearly}
        requested = params.get("time_grains") or ["monthly", "quarterly", "yearly"]
        run_monthly   = monthly   if "monthly"   in requested else monthly.iloc[0:0]
        run_quarterly = quarterly if "quarterly" in requested else quarterly.iloc[0:0]
        run_yearly    = yearly    if "yearly"    in requested else yearly.iloc[0:0]
        logger.info(f"[cfo_anomaly] Grains: {requested}")

        logger.info("[cfo_anomaly] Detecting anomalies...")
        anomalies = _cfo.run_detection(run_monthly, run_quarterly, run_yearly)

        if not anomalies:
            return {"anomalies": [], "summary": {"total_anomalies": 0}, "run_meta": {"run_id": run_id}}

        anomalies = _cfo.assign_actions(anomalies)

        no_llm = params.get("no_llm", False)
        if not no_llm:
            logger.info(f"[cfo_anomaly] LLM enrichment ({len(anomalies)} anomalies)...")
            anomalies = _cfo.llm_enrich(anomalies)
        else:
            for a in anomalies:
                a["llm_recommendation"] = ""

        _cfo.save_results(anomalies, run_id, run_monthly, run_quarterly, run_yearly)

        sev_counts = {}
        grain_counts = {}
        for a in anomalies:
            sev_counts[a["severity"]] = sev_counts.get(a["severity"], 0) + 1
            grain_counts[a["metric_grain"]] = grain_counts.get(a["metric_grain"], 0) + 1

        return {
            "anomalies": anomalies,
            "summary": {
                "total_anomalies": len(anomalies),
                "by_severity": sev_counts,
                "by_grain": grain_counts,
                "run_id": run_id,
                "output_dir": output_dir,
            },
            "run_meta": {
                "pipeline_key": "cfo_anomaly",
                "session_id": session_id,
                "run_id": run_id,
            },
        }

    except Exception as e:
        logger.error(f"[cfo_anomaly] run failed: {e}", exc_info=True)
        return {"error": str(e), "anomalies": [], "run_meta": {"run_id": run_id}}
    finally:
        try:
            _db = sys.modules.get("shared.db")
            if _db:
                _db.clear_credentials()
        except Exception:
            pass
