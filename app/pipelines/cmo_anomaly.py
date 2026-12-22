"""
CMO Customer Analytics Anomaly Detection Pipeline — Registry Wrapper

Wraps the bespoke CMO pipeline (cmo_pipeline.py) for the SI registry.
- DB: CogitX_Customer360 (Azure SQL, credentials from anomaly_detection/.env)
- Tables: 18 tables (10 facts + 8 dims, hardcoded in cmo_pipeline.py)
- Detection: 9 streams, 41 KPIs, weekly grain
- Session: 347edd55-4fce-41da-9cf5-c0513763c451
"""
import os
import sys
import logging
from datetime import datetime
from typing import Any, Dict, List

logger = logging.getLogger(__name__)

# ── Path bootstrap ─────────────────────────────────────────────────────────────
_PIPELINE_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
    "anomaly_detection"
)
if _PIPELINE_DIR not in sys.path:
    sys.path.insert(0, _PIPELINE_DIR)

from dotenv import load_dotenv
load_dotenv(os.path.join(_PIPELINE_DIR, ".env"), override=False)


# ─── Session credential helper ────────────────────────────────────────────────

def _get_session_creds(workspace_id: str):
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
        logger.warning(f"[cmo_anomaly] _get_session_creds failed: {e}")
        return None


# ─── REQUIRED: metadata ───────────────────────────────────────────────────────

def metadata() -> dict:
    return {
        "pipeline_key": "cmo_anomaly",
        "name": "CMO Customer Analytics Anomaly Detector",
        "description": (
            "Detects anomalies across 9 customer analytics streams (41 KPIs) "
            "from CogitX_Customer360 DB. Weekly grain. "
            "Streams: customer_behavior, transactions, missions, category, "
            "sessions, campaigns, acquisition, loyalty, promotions."
        ),
        "version": "1.0",
        "kpis": [
            # Stream 1: Customer Behavior
            "active_customers", "total_spend", "spend_per_active",
            "avg_trips", "category_breadth", "promo_spend_share", "avg_days_since_last",
            # Stream 2: Transactions
            "total_revenue", "trips", "avg_basket_value",
            "items_per_trip", "trip_frequency", "discount_rate", "promo_penetration",
            # Stream 3: Missions
            "mission_trips", "mission_revenue", "mission_abv",
            # Stream 4: Category
            "category_revenue", "gross_margin", "avg_unit_price",
            # Stream 5: Sessions
            "total_sessions", "conversion_rate", "cart_abandon_rate",
            # Stream 6: Campaigns
            "impressions", "clicks", "cost", "ctr",
            "cpc", "attributed_cpa", "attributed_roas",
            # Stream 7: Acquisition
            "new_customers", "avg_cac", "avg_days_first_order", "first_order_roas",
            # Stream 8: Loyalty
            "points_earned", "points_redeemed", "net_points", "redemption_ratio",
            # Stream 9: Promotions
            "redemption_rate", "treated_spend_lift", "subsidy_share",
        ],
        "tables": [
            # Facts
            "FactCustomerWeekSnapshot", "FactTransactionHeader", "FactTransactionLine",
            "FactSessionSummary", "FactProductInteraction", "FactCampaignDaily",
            "FactCustomerAcquisition", "FactPromotionExposure", "FactLoyaltyEvent",
            "FactBusinessEvent",
            # Dims
            "DimCustomer", "DimProduct", "DimPromotion", "DimCampaign",
            "DimDate", "DimChannel", "DimMission", "DimAcquisitionSource",
        ],
        "grain_options": {
            # dimensions = which streams to run (selected_dimensions in schedule form)
            "dimensions": [
                "customer_behavior", "transactions", "missions", "category",
                "sessions", "campaigns", "acquisition", "loyalty", "promotions",
            ],
            "time_grains": ["weekly"],
        },
    }


# ─── REQUIRED: run ────────────────────────────────────────────────────────────

def run(
    session_id: str,
    selected_kpis: List[str],
    selected_dimensions: List[str],  # stream names to run; empty = all 9 streams
    params: Dict[str, Any],
) -> dict:
    """
    Run the CMO anomaly detection pipeline.

    Args:
        session_id:          SI session (for logging / output routing)
        selected_kpis:       KPI names to include; empty = all per selected streams
        selected_dimensions: Stream names to run (e.g. ["transactions", "loyalty"]);
                             empty = all 9 streams
        params:              no_llm (bool), baseline_weeks (int)
    """
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    logger.info(f"[cmo_anomaly] run={run_id} session={session_id} "
                f"streams={selected_dimensions} kpis={selected_kpis}")

    output_dir = os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
        "anomaly_results", "cmo"
    )
    os.makedirs(output_dir, exist_ok=True)

    try:
        import anomaly_detection.cmo_pipeline as _cmo
        import anomaly_detection.shared.db as _db

        _cmo.OUTPUT_DIR = output_dir

        creds = _get_session_creds(session_id)
        if creds:
            _db.set_credentials(creds["server"], creds["username"], creds["password"])
            logger.info(f"[cmo_anomaly] Using session creds: server={creds['server']}")
        else:
            logger.info("[cmo_anomaly] No session creds found — falling back to .env")

        # Which streams to run
        all_streams = list(_cmo.STREAMS.keys())
        streams_to_run = [s for s in selected_dimensions if s in all_streams] if selected_dimensions else all_streams

        # Override detection params if provided
        if params.get("baseline_weeks"):
            _cmo.DETECTION["baseline_weeks"] = int(params["baseline_weeks"])

        # Per-stream: optionally restrict KPIs
        active_streams = {}
        for stream_name in streams_to_run:
            cfg = dict(_cmo.STREAMS[stream_name])
            if selected_kpis:
                cfg["kpis"] = {k: v for k, v in cfg["kpis"].items() if k in selected_kpis}
                if not cfg["kpis"]:
                    continue
            active_streams[stream_name] = cfg

        all_gold = []
        all_stats = {}

        for stream_name, cfg in active_streams.items():
            logger.info(f"[cmo_anomaly] Stream: {stream_name} — {cfg['label']}")
            try:
                weekly, _ = _cmo.load_and_aggregate(stream_name, cfg)
                if weekly is None or len(weekly) == 0:
                    logger.info(f"[cmo_anomaly] {stream_name}: no data, skipping")
                    continue

                gold, stats = _cmo.run_detection(weekly, stream_name, cfg, run_id)
                all_gold.extend(gold)
                all_stats[stream_name] = stats

            except Exception as e:
                logger.error(f"[cmo_anomaly] stream {stream_name} failed: {e}", exc_info=True)
                continue

        if not all_gold:
            return {"anomalies": [], "summary": {"total_anomalies": 0}, "run_meta": {"run_id": run_id}}

        all_gold.sort(key=lambda x: x.get("deviation_score", 0), reverse=True)

        # Business event attribution
        try:
            all_gold = _cmo.event_attribution(all_gold)
        except Exception as e:
            logger.warning(f"[cmo_anomaly] event attribution skipped: {e}")

        no_llm = params.get("no_llm", False)
        if not no_llm:
            logger.info(f"[cmo_anomaly] LLM enrichment ({len(all_gold)} anomalies)...")
            all_gold = _cmo.llm_enrich(all_gold)
        else:
            for r in all_gold:
                r["llm_recommendation"] = ""

        summary = _cmo.save_results(all_gold, all_stats, run_id)

        return {
            "anomalies": all_gold,
            "summary": {
                "total_anomalies": len(all_gold),
                "streams_run": list(all_stats.keys()),
                "by_severity": summary.get("by_severity", {}),
                "by_stream": summary.get("by_stream", {}),
                "run_id": run_id,
                "output_dir": output_dir,
            },
            "run_meta": {
                "pipeline_key": "cmo_anomaly",
                "session_id": session_id,
                "run_id": run_id,
            },
        }

    except Exception as e:
        logger.error(f"[cmo_anomaly] run failed: {e}", exc_info=True)
        return {"error": str(e), "anomalies": [], "run_meta": {"run_id": run_id}}
    finally:
        try:
            import anomaly_detection.shared.db as _db
            _db.clear_credentials()
        except Exception:
            pass
