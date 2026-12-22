"""
CFO Anomaly Detection Pipeline — P&L Group x Property x Time

Detects anomalies in Closing_Balance_ftm for each PnL_Group (Revenue, EBITDA,
Cost, PAT, etc.) per property across monthly, quarterly, and yearly grains.

Uses robust two-pass decomposition + MAD thresholding + log-scaled scoring.

Usage:
    python cfo_pipeline.py
    python cfo_pipeline.py --no-llm
    python cfo_pipeline.py --properties "PVR Juhu" "PVR Forum"

Output (in results/cfo/):
    cfo_anomalies_<run_id>.json / .csv   — anomaly records with LLM recommendations
    cfo_anomalies_<run_id>_summary.json  — run metadata
"""

import os
import hashlib
import json
import argparse
from datetime import datetime

import pandas as pd
import numpy as np
import warnings
warnings.filterwarnings("ignore")

from dotenv import load_dotenv
load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

from shared.db import load_table
from shared.detection import detect_anomalies
from shared.llm import enrich_with_llm
from cfo_data_quality import run_quality_checks


# ============================================================
# CONFIG
# ============================================================

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
OUTPUT_DIR = os.path.join(BASE_DIR, "results", "cfo")

DB_NAME = os.getenv("CFO_DB", "cfo-data")
TABLE_NAME = os.getenv("CFO_TABLE", "convtbl_VW_fdb_trial_bal_summarised")

K = 3.0
MIN_PERIODS_MONTHLY = 6
MIN_PERIODS_QUARTERLY = 4
MIN_PERIODS_YEARLY = 3
TREND_WINDOW = 3
EVAL_WINDOW_MONTHLY = 3
EVAL_WINDOW_QUARTERLY = 2
EVAL_WINDOW_YEARLY = 1

SEV_THRESHOLDS = {"critical": 50, "high": 25, "medium": 10}


# ============================================================
# STEP 1 — LOAD DATA FROM AZURE SQL
# ============================================================

def load_data(properties=None):
    df = load_table(TABLE_NAME, db_name=DB_NAME)

    df["Closing_Balance_ftm"] = pd.to_numeric(df["Closing_Balance_ftm"], errors="coerce").fillna(0)
    df["Month_Number"] = pd.to_numeric(df["Month_Number"], errors="coerce")

    if properties:
        df = df[df["MIS_Location_Name"].isin(properties)]

    # Revenue cannot be negative — clamp to 0 and warn
    revenue_mask = df["PnL_Group"].str.lower().str.contains("revenue", na=False)
    neg_revenue = revenue_mask & (df["Closing_Balance_ftm"] < 0)
    neg_count = neg_revenue.sum()
    if neg_count > 0:
        print(f"         ⚠ {neg_count:,} negative Revenue rows found — clamped to 0")
        df.loc[neg_revenue, "Closing_Balance_ftm"] = 0

    print(f"         {len(df):,} rows x {df.shape[1]} columns")
    print(f"         Properties: {df['MIS_Location_Name'].nunique()}")
    print(f"         PnL Groups: {df['PnL_Group'].nunique()}")
    print(f"         Fin Years: {sorted(df['Fin_year'].dropna().unique())}")
    return df


# ============================================================
# STEP 2 — AGGREGATE
# ============================================================

def aggregate(df):
    monthly = df.groupby(
        ["MIS_Location_Name", "PnL_Group", "Fin_year", "Month_Number", "Qtr"],
        as_index=False
    )["Closing_Balance_ftm"].sum()
    monthly.rename(columns={"Closing_Balance_ftm": "value"}, inplace=True)
    monthly["Month_Number"] = monthly["Month_Number"].astype(int)
    monthly.sort_values(["MIS_Location_Name", "PnL_Group", "Fin_year", "Month_Number"], inplace=True)

    quarterly = monthly.groupby(
        ["MIS_Location_Name", "PnL_Group", "Fin_year", "Qtr"],
        as_index=False
    )["value"].sum()
    quarterly.sort_values(["MIS_Location_Name", "PnL_Group", "Fin_year", "Qtr"], inplace=True)

    yearly = monthly.groupby(
        ["MIS_Location_Name", "PnL_Group", "Fin_year"],
        as_index=False
    )["value"].sum()
    yearly.sort_values(["MIS_Location_Name", "PnL_Group", "Fin_year"], inplace=True)

    print(f"         Monthly: {len(monthly):,} | Quarterly: {len(quarterly):,} | Yearly: {len(yearly):,}")
    return monthly, quarterly, yearly


# ============================================================
# STEP 3 — RUN DETECTION (all grains)
# ============================================================

def run_detection(monthly, quarterly, yearly):
    all_anomalies = []

    # --- Monthly ---
    m_count = 0
    for (prop, pnl), grp in monthly.groupby(["MIS_Location_Name", "PnL_Group"]):
        grp = grp.sort_values(["Fin_year", "Month_Number"]).reset_index(drop=True)
        result = detect_anomalies(
            grp["value"].values, grp["Month_Number"].values,
            k=K, eval_window=EVAL_WINDOW_MONTHLY,
            min_periods=MIN_PERIODS_MONTHLY, trend_window=TREND_WINDOW,
            severity_thresholds=SEV_THRESHOLDS, severity_is_lakhs=True
        )
        if result["skipped"]:
            continue
        for a in result["anomalies"]:
            idx = a.pop("idx")
            row = grp.iloc[idx]
            a["property_name"] = prop
            a["metric_name"] = pnl
            a["metric_label"] = pnl
            a["metric_grain"] = "monthly"
            a["fin_year"] = row["Fin_year"]
            a["month"] = int(row["Month_Number"])
            a["qtr"] = row["Qtr"]
            a["deviation_lakhs"] = round(a["deviation_abs"] / 1e5, 2)
            a["series_mad_lakhs"] = round(a.pop("series_mad") / 1e5, 2)
            a["series_smad_lakhs"] = round(a.pop("series_smad") / 1e5, 2)
            all_anomalies.append(a)
            m_count += 1

    # --- Quarterly ---
    qtr_map = {}
    for q in quarterly["Qtr"].unique():
        try:
            qtr_map[q] = int(str(q).replace("Q", "").replace("q", "").strip())
        except Exception:
            qtr_map[q] = hash(q) % 4 + 1

    q_count = 0
    for (prop, pnl), grp in quarterly.groupby(["MIS_Location_Name", "PnL_Group"]):
        grp = grp.sort_values(["Fin_year", "Qtr"]).reset_index(drop=True)
        period_arr = np.array([qtr_map.get(q, 1) for q in grp["Qtr"].values])
        result = detect_anomalies(
            grp["value"].values, period_arr,
            k=K, eval_window=EVAL_WINDOW_QUARTERLY,
            min_periods=MIN_PERIODS_QUARTERLY,
            trend_window=min(TREND_WINDOW, max(3, len(grp) // 3)),
            severity_thresholds=SEV_THRESHOLDS, severity_is_lakhs=True
        )
        if result["skipped"]:
            continue
        for a in result["anomalies"]:
            idx = a.pop("idx")
            row = grp.iloc[idx]
            a["property_name"] = prop
            a["metric_name"] = pnl
            a["metric_label"] = pnl
            a["metric_grain"] = "quarterly"
            a["fin_year"] = row["Fin_year"]
            a["month"] = None
            a["qtr"] = row["Qtr"]
            a["deviation_lakhs"] = round(a["deviation_abs"] / 1e5, 2)
            a["series_mad_lakhs"] = round(a.pop("series_mad") / 1e5, 2)
            a["series_smad_lakhs"] = round(a.pop("series_smad") / 1e5, 2)
            all_anomalies.append(a)
            q_count += 1

    # --- Yearly ---
    def fy_sort_key(fy):
        try:
            return int(str(fy).replace("FY-", "").replace("FY", "").replace("-", ""))
        except Exception:
            return 0

    y_count = 0
    for (prop, pnl), grp in yearly.groupby(["MIS_Location_Name", "PnL_Group"]):
        grp = grp.copy()
        grp["_fy_sort"] = grp["Fin_year"].apply(fy_sort_key)
        grp = grp.sort_values("_fy_sort").reset_index(drop=True)
        result = detect_anomalies(
            grp["value"].values, grp["_fy_sort"].values,
            k=K, eval_window=EVAL_WINDOW_YEARLY,
            min_periods=MIN_PERIODS_YEARLY,
            trend_window=min(3, max(3, len(grp))),
            severity_thresholds=SEV_THRESHOLDS, severity_is_lakhs=True
        )
        if result["skipped"]:
            continue
        for a in result["anomalies"]:
            idx = a.pop("idx")
            row = grp.iloc[idx]
            a["property_name"] = prop
            a["metric_name"] = pnl
            a["metric_label"] = pnl
            a["metric_grain"] = "yearly"
            a["fin_year"] = row["Fin_year"]
            a["month"] = None
            a["qtr"] = None
            a["deviation_lakhs"] = round(a["deviation_abs"] / 1e5, 2)
            a["series_mad_lakhs"] = round(a.pop("series_mad") / 1e5, 2)
            a["series_smad_lakhs"] = round(a.pop("series_smad") / 1e5, 2)
            all_anomalies.append(a)
            y_count += 1

    print(f"         Monthly: {m_count} | Quarterly: {q_count} | Yearly: {y_count} | Total: {len(all_anomalies)}")
    return all_anomalies


# ============================================================
# STEP 4 — ASSIGN ACTIONS (rule-based)
# ============================================================

PNL_CATEGORIES = {
    "revenue": ["Revenue", "Sale of Tickets", "Sale of F&B", "Ad Income", "Other operating revenues",
                 "Other Income", "Revenue from Operations"],
    "cost": ["Cost", "Cost of Goods Sold", "COGS", "Film Hire Charges", "Employee Cost",
             "Others Operating Expenses", "Operating Expenses", "Finance Cost", "Depreciation",
             "Administrative Expenses"],
    "margin": ["EBITDA", "PAT", "PBT", "EBIT", "Gross Profit", "Net Profit", "Operating Profit"],
}


def _classify_pnl(pnl_group):
    pnl_lower = pnl_group.lower()
    for category, keywords in PNL_CATEGORIES.items():
        for kw in keywords:
            if kw.lower() in pnl_lower or pnl_lower in kw.lower():
                return category
    return "other"


def assign_actions(anomalies):
    for a in anomalies:
        pnl = a["metric_name"]
        direction = a["direction"]
        category = _classify_pnl(pnl)
        dev_pct = abs(a["deviation_pct"]) if a["deviation_pct"] else 0

        if category == "revenue":
            if direction == "below":
                a["action"] = "INVESTIGATE REVENUE DROP"
                a["reason"] = (
                    f"{pnl} at {a['property_name']} dropped {dev_pct:.0f}% below expected "
                    f"in {a['fin_year']} — review occupancy, pricing, or market conditions"
                )
            else:
                a["action"] = "VALIDATE REVENUE SURGE"
                a["reason"] = (
                    f"{pnl} at {a['property_name']} rose {dev_pct:.0f}% above expected "
                    f"in {a['fin_year']} — identify driver and assess sustainability"
                )

        elif category == "cost":
            if direction == "above":
                a["action"] = "AUDIT COST SPIKE"
                a["reason"] = (
                    f"{pnl} at {a['property_name']} up {dev_pct:.0f}% above expected "
                    f"in {a['fin_year']} — check vendor terms, one-off charges, or operational inefficiency"
                )
            else:
                a["action"] = "VALIDATE COST REDUCTION"
                a["reason"] = (
                    f"{pnl} at {a['property_name']} dropped {dev_pct:.0f}% — "
                    f"confirm genuine savings vs deferred expense or booking error"
                )

        elif category == "margin":
            if direction == "below":
                a["action"] = "MARGIN ALERT"
                a["reason"] = (
                    f"{pnl} at {a['property_name']} fell {dev_pct:.0f}% below expected "
                    f"in {a['fin_year']} — review cost-to-revenue ratio and identify margin pressure"
                )
            else:
                a["action"] = "MARGIN IMPROVEMENT"
                a["reason"] = (
                    f"{pnl} at {a['property_name']} rose {dev_pct:.0f}% above expected "
                    f"in {a['fin_year']} — identify efficiency gains and replicate"
                )

        else:
            if direction == "below":
                a["action"] = "INVESTIGATE DECLINE"
                a["reason"] = f"{pnl} at {a['property_name']} dropped {dev_pct:.0f}% below expected in {a['fin_year']}"
            else:
                a["action"] = "INVESTIGATE SURGE"
                a["reason"] = f"{pnl} at {a['property_name']} rose {dev_pct:.0f}% above expected in {a['fin_year']}"

    action_counts = {}
    for a in anomalies:
        action_counts[a["action"]] = action_counts.get(a["action"], 0) + 1
    print(f"         Actions: {action_counts}")
    return anomalies


# ============================================================
# STEP 5 — LLM ENRICHMENT
# ============================================================

CFO_SYSTEM_PROMPT = (
    "You are a CFO-level finance analyst for PVR INOX. "
    "Given a P&L anomaly from the trial balance, write 1-2 sentences: "
    "what likely caused it and what the finance team should do. "
    "Be specific — reference the property, PnL line item, period, magnitude, "
    "and trend direction. Consider whether the trend was already rising/declining. "
    "No filler. No bullet points."
)

MONTH_NAMES = {1: "Jan", 2: "Feb", 3: "Mar", 4: "Apr", 5: "May", 6: "Jun",
               7: "Jul", 8: "Aug", 9: "Sep", 10: "Oct", 11: "Nov", 12: "Dec"}


def _format_cfo_message(a):
    period_str = a["fin_year"]
    if a["metric_grain"] == "monthly" and a.get("month"):
        period_str += f" {MONTH_NAMES.get(a['month'], '')} (Month {a['month']})"
    elif a["metric_grain"] == "quarterly" and a.get("qtr"):
        period_str += f" {a['qtr']}"

    return (
        f"Property: {a['property_name']}\n"
        f"PnL Line Item: {a['metric_name']}\n"
        f"Period: {period_str} ({a['metric_grain']})\n"
        f"Observed: {a['observed_value']:,.0f} vs Expected: {a['expected_value']:,.0f} "
        f"({a['direction']}, {a['deviation_pct']:+.1f}%)\n"
        f"Deviation: {a['deviation_lakhs']:.1f} lakhs\n"
        f"Trend direction: {a['trend_direction']} | Trend value: {a['trend_value']:,.0f} | Seasonal: {a['seasonal_value']:,.0f}\n"
        f"Severity: {a['severity']} (score {a['deviation_score']})\n"
        f"Series MAD: {a['series_mad_lakhs']:.1f}L | Series length: {a['series_length']} periods\n"
        f"Rule-based action: {a['action']} — {a['reason']}"
    )


def llm_enrich(anomalies):
    return enrich_with_llm(anomalies, CFO_SYSTEM_PROMPT, _format_cfo_message)


# ============================================================
# STEP 6 — SAVE RESULTS
# ============================================================

def save_results(anomalies, run_id, monthly, quarterly, yearly):
    os.makedirs(OUTPUT_DIR, exist_ok=True)

    for a in anomalies:
        seg_key = f"Property={a['property_name']}|PnL={a['metric_name']}"
        period_key = f"{a['fin_year']}"
        if a["metric_grain"] == "monthly":
            period_key += f"|M{a.get('month', '')}"
        elif a["metric_grain"] == "quarterly":
            period_key += f"|{a.get('qtr', '')}"

        a["anomaly_id"] = hashlib.md5(
            f"{seg_key}|{a['metric_grain']}|{period_key}".encode()
        ).hexdigest()
        a["run_id"] = run_id
        a["detected_at"] = datetime.now().isoformat(timespec="seconds")
        a["segment_key"] = seg_key
        a["segment_label"] = f"{a['property_name']} / {a['metric_name']}"
        a["method"] = "robust_decomposition_mad"
        a["baseline_window"] = "full_series"
        a["status"] = "new"

    field_order = [
        "anomaly_id", "run_id", "detected_at",
        "metric_name", "metric_label", "metric_grain",
        "segment_key", "segment_label", "property_name",
        "fin_year", "month", "qtr",
        "observed_value", "expected_value",
        "trend_value", "seasonal_value", "trend_direction",
        "deviation_abs", "deviation_pct", "deviation_lakhs", "deviation_score",
        "direction", "severity",
        "method", "baseline_window",
        "series_mad_lakhs", "series_smad_lakhs", "series_length",
        "status", "action", "reason", "llm_recommendation",
    ]

    ordered = []
    for a in anomalies:
        rec = {}
        for f in field_order:
            rec[f] = a.get(f)
        for k, v in a.items():
            if k not in rec:
                rec[k] = v
        for k, v in rec.items():
            if isinstance(v, (np.integer,)):
                rec[k] = int(v)
            elif isinstance(v, (np.floating,)):
                rec[k] = float(v)
            elif isinstance(v, np.bool_):
                rec[k] = bool(v)
        ordered.append(rec)

    # File saving removed — results go to the database only.
    sev_counts, grain_counts, pnl_counts, action_counts, prop_counts = {}, {}, {}, {}, {}
    for a in ordered:
        sev_counts[a["severity"]] = sev_counts.get(a["severity"], 0) + 1
        grain_counts[a["metric_grain"]] = grain_counts.get(a["metric_grain"], 0) + 1
        pnl_counts[a["metric_name"]] = pnl_counts.get(a["metric_name"], 0) + 1
        action_counts[a.get("action", "N/A")] = action_counts.get(a.get("action", "N/A"), 0) + 1
        prop_counts[a["property_name"]] = prop_counts.get(a["property_name"], 0) + 1

    print(f"         {len(ordered)} anomalies ready for DB")


# ============================================================
# MAIN
# ============================================================

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-llm", action="store_true", help="Skip LLM enrichment")
    parser.add_argument("--properties", nargs="+", help="Filter to specific properties")
    args = parser.parse_args()

    run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    print(f"{'=' * 60}")
    print(f"  CFO Anomaly Detection Pipeline — Run {run_id}")
    print(f"{'=' * 60}")

    print(f"\n[Step 1] Loading data from Azure SQL [{DB_NAME}/{TABLE_NAME}]...")
    df = load_data(properties=args.properties)

    print(f"\n[Step 1b] Running data quality checks...")
    dq_report = run_quality_checks(df, label=f"Pipeline Run {run_id}", save_dir=OUTPUT_DIR)
    if dq_report.failed > 0:
        print(f"  ⚠ {dq_report.failed} data quality issues found — pipeline will continue.\n")

    print(f"\n[Step 2] Aggregating (monthly / quarterly / yearly)...")
    monthly, quarterly, yearly = aggregate(df)

    print(f"\n[Step 3] Detecting anomalies (K={K})...")
    anomalies = run_detection(monthly, quarterly, yearly)

    if anomalies:
        print(f"\n[Step 4] Assigning action recommendations...")
        anomalies = assign_actions(anomalies)

        if not args.no_llm:
            print(f"\n[Step 5] Generating LLM recommendations ({len(anomalies)} anomalies)...")
            anomalies = llm_enrich(anomalies)
        else:
            for a in anomalies:
                a["llm_recommendation"] = ""

        print(f"\n[Step 6] Saving results...")
        save_results(anomalies, run_id, monthly, quarterly, yearly)
    else:
        print("\n  No anomalies detected.")

    print(f"\n{'=' * 60}")
    print(f"  Done. {len(anomalies)} anomalies saved to database.")
    print(f"{'=' * 60}")
