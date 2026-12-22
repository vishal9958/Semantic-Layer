"""
CMO Customer Anomaly Detection Pipeline — Multi-Stream Weekly

Detects anomalies across all CogitX_Customer360_DW data streams:
  Stream 1: customer_behavior  — FactCustomerWeekSnapshot + DimCustomer
  Stream 2: transactions       — FactTransactionHeader + DimCustomer + DimDate
  Stream 3: missions           — FactTransactionHeader + DimMission + DimCustomer + DimDate
  Stream 4: category           — FactTransactionLine + FactTransactionHeader + DimProduct + DimDate
  Stream 5: sessions           — FactSessionSummary + DimDate
  Stream 6: campaigns          — FactCampaignDaily + DimCampaign + DimDate
  Stream 7: acquisition        — FactCustomerAcquisition + DimAcquisitionSource + DimDate
  Stream 8: loyalty            — FactLoyaltyEvent + DimDate
  Stream 9: promotions         — FactPromotionExposure + DimPromotion + DimCustomer

Attribution: FactBusinessEvent (intervention ledger, +/-14 day window per R13)

Usage:
    python cmo_pipeline.py                          # all streams, with LLM
    python cmo_pipeline.py --no-llm                 # all streams, no LLM
    python cmo_pipeline.py --stream customer_behavior
    python cmo_pipeline.py --stream transactions --stream campaigns
    python cmo_pipeline.py --list-streams

Output (in results/cmo/):
    cmo_anomalies_<run_id>.json / .csv
    cmo_anomalies_<run_id>_summary.json
"""

import os
import hashlib
import json
import argparse
from datetime import datetime, timedelta

import pandas as pd
import numpy as np
import warnings
warnings.filterwarnings("ignore")

from dotenv import load_dotenv
load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

from shared.db import load_table, get_connection
from shared.detection import detect_anomalies
from shared.llm import enrich_with_llm
from cmo_data_quality import run_quality_checks


# ============================================================
# CONFIG
# ============================================================

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_NAME = os.getenv("CMO_DB", "CogitX_Customer360")
DATA_SOURCE = f"DB: {DB_NAME}"
OUTPUT_DIR = os.path.join(BASE_DIR, "results", "cmo")

# Table names from .env (all 18 tables)
T = {
    "FactCustomerWeekSnapshot":  os.getenv("CMO_FACT_CUSTOMER_WEEK", "FactCustomerWeekSnapshot"),
    "FactTransactionHeader":     os.getenv("CMO_FACT_TRANSACTION_HEADER", "FactTransactionHeader"),
    "FactTransactionLine":       os.getenv("CMO_FACT_TRANSACTION_LINE", "FactTransactionLine"),
    "FactSessionSummary":        os.getenv("CMO_FACT_SESSION_SUMMARY", "FactSessionSummary"),
    "FactProductInteraction":    os.getenv("CMO_FACT_PRODUCT_INTERACTION", "FactProductInteraction"),
    "FactCampaignDaily":         os.getenv("CMO_FACT_CAMPAIGN_DAILY", "FactCampaignDaily"),
    "FactCustomerAcquisition":   os.getenv("CMO_FACT_CUSTOMER_ACQUISITION", "FactCustomerAcquisition"),
    "FactPromotionExposure":     os.getenv("CMO_FACT_PROMO_EXPOSURE", "FactPromotionExposure"),
    "FactLoyaltyEvent":          os.getenv("CMO_FACT_LOYALTY_EVENT", "FactLoyaltyEvent"),
    "FactBusinessEvent":         os.getenv("CMO_FACT_BUSINESS_EVENT", "FactBusinessEvent"),
    "DimCustomer":               os.getenv("CMO_DIM_CUSTOMER", "DimCustomer"),
    "DimProduct":                os.getenv("CMO_DIM_PRODUCT", "DimProduct"),
    "DimPromotion":              os.getenv("CMO_DIM_PROMOTION", "DimPromotion"),
    "DimCampaign":               os.getenv("CMO_DIM_CAMPAIGN", "DimCampaign"),
    "DimDate":                   os.getenv("CMO_DIM_DATE", "DimDate"),
    "DimChannel":                os.getenv("CMO_DIM_CHANNEL", "DimChannel"),
    "DimMission":                os.getenv("CMO_DIM_MISSION", "DimMission"),
    "DimAcquisitionSource":      os.getenv("CMO_DIM_ACQUISITION_SOURCE", "DimAcquisitionSource"),
}

DETECTION = {
    "method": "stl_mad",
    "baseline_weeks": 26,
    "min_periods": 12,
    "k": 3.0,
    "eval_window": 8,
    "trend_window": 4,
}


# ============================================================
# STREAM DEFINITIONS — queries, KPIs, severity, actions
# ============================================================

STREAMS = {}

# ── Stream 1: Customer Behavior ──────────────────────────────
# Tables: FactCustomerWeekSnapshot + DimCustomer (IsCurrent=1, R01)
# KPIs: K03 Active Customers, K18 Spend/Active Week, K06-proxy Trip Frequency,
#        K24 Category Breadth, K36 Promo Spend Share, K23 Repurchase Latency

STREAMS["customer_behavior"] = {
    "label": "Customer Behavior (Weekly Snapshot)",
    "query": (
        "SELECT s.CustomerKey, s.WeekStartDateKey, s.SpendGBP, s.Trips, "
        "       s.ActiveFlag, s.DistinctCategories, s.PromoSpendShare, s.DaysSinceLastTrip, "
        "       c.BehaviorSegment, c.LifecycleStage, c.LoyaltyTier, c.AnchorCategory "
        f"FROM [{T['FactCustomerWeekSnapshot']}] s "
        f"JOIN [{T['DimCustomer']}] c ON c.CustomerKey = s.CustomerKey AND c.IsCurrent = 1"
    ),
    "time_key": "WeekStartDateKey",
    "segment_col": "BehaviorSegment",
    "kpis": {
        "active_customers":   {"label": "Active Customers (K03)",          "severity": {"critical": 100, "high": 50, "medium": 20}},
        "total_spend":        {"label": "Total Spend GBP (K16)",           "severity": {"critical": 10000, "high": 5000, "medium": 1000}},
        "spend_per_active":   {"label": "Spend per Active Customer (K18)", "severity": {"critical": 30, "high": 15, "medium": 5}},
        "avg_trips":          {"label": "Avg Trips per Customer (K06)",    "severity": {"critical": 1.0, "high": 0.5, "medium": 0.2}},
        "category_breadth":   {"label": "Avg Category Breadth (K24)",      "severity": {"critical": 2.0, "high": 1.0, "medium": 0.5}},
        "promo_spend_share":  {"label": "Avg Promo Spend Share (K36)",     "severity": {"critical": 0.15, "high": 0.08, "medium": 0.03}},
        "avg_days_since_last": {"label": "Avg Days Since Last Trip (K23)", "severity": {"critical": 10, "high": 5, "medium": 2}},
    },
    "actions": {
        ("active_customers", "below"):    ("RETENTION ALERT", "Active customer count dropped — investigate churn drivers and segment migration"),
        ("active_customers", "above"):    ("GROWTH SIGNAL", "Active customer count surged — validate acquisition or reactivation source"),
        ("total_spend", "below"):         ("REVENUE ALERT", "Segment spend declined — decompose into frequency x basket value (see K01 tree)"),
        ("total_spend", "above"):         ("REVENUE UPLIFT", "Spend surge — check if organic demand or promo-driven (K36)"),
        ("spend_per_active", "below"):    ("BASKET VALUE ALERT", "Per-customer spend dropped — check price sensitivity, basket narrowing (K24), or mission shift (K41)"),
        ("spend_per_active", "above"):    ("BASKET VALUE UPLIFT", "Per-customer spend rose — validate if sustainable or event-driven"),
        ("avg_trips", "below"):           ("FREQUENCY ALERT", "Trip frequency dropped — customers visiting less, check Stock-Up mission loss (T06)"),
        ("avg_trips", "above"):           ("FREQUENCY UPLIFT", "Trip frequency surged — check if promo-driven or habit formation"),
        ("category_breadth", "below"):    ("BASKET NARROWING", "Category breadth shrinking — early churn signal, customers losing stock-up missions first (T06)"),
        ("category_breadth", "above"):    ("BASKET EXPANSION", "Category breadth expanding — cross-sell working"),
        ("promo_spend_share", "below"):   ("ORGANIC GROWTH", "Promo dependency decreased — positive signal for margin"),
        ("promo_spend_share", "above"):   ("PROMO DEPENDENCY", "Promo spend share spiked — check incrementality via FactPromotionExposure DiD (R05), not redemption alone"),
        ("avg_days_since_last", "below"): ("REACTIVATION", "Customers returning sooner — engagement improving"),
        ("avg_days_since_last", "above"): ("LAPSING ALERT", "Days since last trip rising — customers drifting (K22)"),
    },
}

# ── Stream 2: Transactions ───────────────────────────────────
# Tables: FactTransactionHeader + DimCustomer (R01) + DimDate (R08)
# KPIs: K01 Total Revenue, K02 Trips, K04 ABV, K05 Items/Trip,
#        K06 Trip Frequency, K07 Discount Rate, K08 Promo Penetration
# Rule R03: Revenue = SUM(BasketValueGBP) at trip level

STREAMS["transactions"] = {
    "label": "Transactions (Trip-Level Sales)",
    "query": (
        "SELECT h.TransactionKey, h.CustomerKey, h.DateKey, "
        "       h.BasketValueGBP, h.ItemCount, h.DiscountGBP, h.PromoFlag, "
        "       c.BehaviorSegment, d.FiscalWeekStart AS WeekStartDateKey "
        f"FROM [{T['FactTransactionHeader']}] h "
        f"JOIN [{T['DimCustomer']}] c ON c.CustomerKey = h.CustomerKey AND c.IsCurrent = 1 "
        f"JOIN [{T['DimDate']}] d ON d.DateKey = h.DateKey"
    ),
    "time_key": "WeekStartDateKey",
    "segment_col": "BehaviorSegment",
    "kpis": {
        "total_revenue":     {"label": "Total Revenue GBP (K01)",    "severity": {"critical": 20000, "high": 10000, "medium": 3000}},
        "trips":             {"label": "Trips (K02)",                "severity": {"critical": 200, "high": 100, "medium": 40}},
        "avg_basket_value":  {"label": "Avg Basket Value GBP (K04)", "severity": {"critical": 15, "high": 8, "medium": 3}},
        "items_per_trip":    {"label": "Items per Trip (K05)",       "severity": {"critical": 3.0, "high": 1.5, "medium": 0.5}},
        "trip_frequency":    {"label": "Trip Frequency (K06)",       "severity": {"critical": 1.0, "high": 0.5, "medium": 0.2}},
        "discount_rate":     {"label": "Discount Rate (K07)",        "severity": {"critical": 0.05, "high": 0.03, "medium": 0.01}},
        "promo_penetration": {"label": "Promo Penetration (K08)",    "severity": {"critical": 0.15, "high": 0.08, "medium": 0.03}},
    },
    "actions": {
        ("total_revenue", "below"):     ("REVENUE DROP", "Total revenue fell — decompose: customers x trips x basket (S7.1)"),
        ("total_revenue", "above"):     ("REVENUE SURGE", "Revenue spike — check if sustainable demand or one-off event"),
        ("trips", "below"):             ("TRAFFIC DROP", "Trip count declined — check if segment-wide or localized"),
        ("trips", "above"):             ("TRAFFIC SURGE", "Trip count surged — validate acquisition or promo-driven"),
        ("avg_basket_value", "below"):  ("BASKET SHRINK", "ABV dropped — check items/trip and price/item (S7.1 decomposition)"),
        ("avg_basket_value", "above"):  ("BASKET GROWTH", "ABV rose — check if price-led or volume-led"),
        ("items_per_trip", "below"):    ("BASKET DEPTH DROP", "Items per trip fell — customers buying less variety per visit"),
        ("items_per_trip", "above"):    ("BASKET DEPTH UP", "Items per trip rose — cross-sell or stock-up behavior"),
        ("trip_frequency", "below"):    ("FREQUENCY DROP", "Trips per customer down — check mission mix and competitive loss"),
        ("trip_frequency", "above"):    ("FREQUENCY UP", "Trips per customer up — habit strengthening or top-up increase"),
        ("discount_rate", "below"):     ("DISCOUNT DOWN", "Markdown rate fell — check if driving customer away or margin gain"),
        ("discount_rate", "above"):     ("DISCOUNT SPIKE", "Markdown rate spiked — check promo calendar and margin impact"),
        ("promo_penetration", "below"): ("ORGANIC TRIPS", "Fewer promo trips — check if demand is self-sustaining"),
        ("promo_penetration", "above"): ("PROMO RELIANCE", "More trips need promos — incrementality check needed (R05)"),
    },
}

# ── Stream 3: Missions ───────────────────────────────────────
# Tables: FactTransactionHeader + DimMission (R12) + DimCustomer + DimDate
# KPIs: K41 Mission Share, K25 Stock-Up trips

STREAMS["missions"] = {
    "label": "Shopping Missions (Trip Typology)",
    "query": (
        "SELECT h.TransactionKey, h.DateKey, h.CustomerKey, h.BasketValueGBP, "
        "       m.MissionName, c.BehaviorSegment, d.FiscalWeekStart AS WeekStartDateKey "
        f"FROM [{T['FactTransactionHeader']}] h "
        f"JOIN [{T['DimMission']}] m ON m.MissionKey = h.MissionKey "
        f"JOIN [{T['DimCustomer']}] c ON c.CustomerKey = h.CustomerKey AND c.IsCurrent = 1 "
        f"JOIN [{T['DimDate']}] d ON d.DateKey = h.DateKey"
    ),
    "time_key": "WeekStartDateKey",
    "segment_col": "MissionName",
    "kpis": {
        "mission_trips":   {"label": "Mission Trips (K41)",       "severity": {"critical": 100, "high": 50, "medium": 20}},
        "mission_revenue": {"label": "Mission Revenue GBP",       "severity": {"critical": 10000, "high": 5000, "medium": 1000}},
        "mission_abv":     {"label": "Mission Avg Basket GBP",    "severity": {"critical": 10, "high": 5, "medium": 2}},
    },
    "actions": {
        ("mission_trips", "below"):   ("MISSION LOSS", "Trip type declining — if Stock-Up, this is the churn canary (T06)"),
        ("mission_trips", "above"):   ("MISSION GAIN", "Trip type growing — validate if structural or event-driven"),
        ("mission_revenue", "below"): ("MISSION REV DROP", "Revenue from this mission type fell"),
        ("mission_revenue", "above"): ("MISSION REV UP", "Revenue from this mission type rose"),
        ("mission_abv", "below"):     ("MISSION BASKET DROP", "Basket value for this mission type fell"),
        ("mission_abv", "above"):     ("MISSION BASKET UP", "Basket value for this mission type rose"),
    },
}

# ── Stream 4: Category Performance ───────────────────────────
# Tables: FactTransactionLine + FactTransactionHeader (R02) + DimProduct + DimDate
# KPIs: K09 Category Revenue, K10 Gross Margin

STREAMS["category"] = {
    "label": "Category Performance (Product Mix)",
    "query": (
        "SELECT l.LineRevenueGBP, l.LineDiscountGBP, l.Quantity, "
        "       p.Category, p.MarginPct, h.DateKey, d.FiscalWeekStart AS WeekStartDateKey "
        f"FROM [{T['FactTransactionLine']}] l "
        f"JOIN [{T['FactTransactionHeader']}] h ON h.TransactionKey = l.TransactionKey "
        f"JOIN [{T['DimProduct']}] p ON p.ProductKey = l.ProductKey "
        f"JOIN [{T['DimDate']}] d ON d.DateKey = h.DateKey"
    ),
    "time_key": "WeekStartDateKey",
    "segment_col": "Category",
    "kpis": {
        "category_revenue": {"label": "Category Revenue GBP (K09)", "severity": {"critical": 5000, "high": 2000, "medium": 500}},
        "gross_margin":     {"label": "Est Gross Margin GBP (K10)", "severity": {"critical": 2000, "high": 1000, "medium": 300}},
        "avg_unit_price":   {"label": "Avg Unit Price GBP",         "severity": {"critical": 2.0, "high": 1.0, "medium": 0.3}},
    },
    "actions": {
        ("category_revenue", "below"): ("CATEGORY DROP", "Category revenue fell — check FactBusinessEvent for PriceChange/StockOut (T01, T02)"),
        ("category_revenue", "above"): ("CATEGORY SURGE", "Category revenue surged — check if substitution effect (T02) or real demand"),
        ("gross_margin", "below"):     ("MARGIN ALERT", "Gross margin fell — check discount depth and supplier cost changes"),
        ("gross_margin", "above"):     ("MARGIN UP", "Gross margin improved — validate sustainability"),
        ("avg_unit_price", "below"):   ("PRICE DROP", "Unit price fell — check FactBusinessEvent PriceChange (R11)"),
        ("avg_unit_price", "above"):   ("PRICE RISE", "Unit price rose — check if supplier pass-through (T01) or mix shift"),
    },
}

# ── Stream 5: Digital Sessions ────────────────────────────────
# Tables: FactSessionSummary + DimDate
# KPIs: K14 Cart Abandonment, K15 Session Conversion Rate

STREAMS["sessions"] = {
    "label": "Digital Sessions (Web/App Conversion)",
    "query": (
        "SELECT s.SessionKey, s.DateKey, s.ConvertedFlag, s.CartAdds, s.ExitStage, "
        "       d.FiscalWeekStart AS WeekStartDateKey "
        f"FROM [{T['FactSessionSummary']}] s "
        f"JOIN [{T['DimDate']}] d ON d.DateKey = s.DateKey"
    ),
    "time_key": "WeekStartDateKey",
    "segment_col": "ExitStage",
    "kpis": {
        "total_sessions":    {"label": "Total Sessions",                "severity": {"critical": 500, "high": 200, "medium": 80}},
        "conversion_rate":   {"label": "Session Conversion Rate (K15)", "severity": {"critical": 0.10, "high": 0.05, "medium": 0.02}},
        "cart_abandon_rate": {"label": "Cart Abandonment Rate (K14)",   "severity": {"critical": 0.15, "high": 0.08, "medium": 0.03}},
    },
    "actions": {
        ("total_sessions", "below"):    ("TRAFFIC DROP", "Session count fell — check campaign delivery and SEO"),
        ("total_sessions", "above"):    ("TRAFFIC SURGE", "Session count surged — validate source quality"),
        ("conversion_rate", "below"):   ("CVR DROP", "Session conversion dropped — check funnel by ExitStage"),
        ("conversion_rate", "above"):   ("CVR UP", "Session conversion improved"),
        ("cart_abandon_rate", "below"): ("ABANDON DOWN", "Cart abandonment improved — checkout friction reduced"),
        ("cart_abandon_rate", "above"): ("ABANDON SPIKE", "Cart abandonment spiked — check checkout UX, pricing, stock"),
    },
}

# ── Stream 6: Campaign Performance ───────────────────────────
# Tables: FactCampaignDaily + DimCampaign + DimDate
# KPIs: K37 CTR, K38 CPC, K39 Attributed CPA, K40 Attributed ROAS
# Warning R10: Attributed metrics are last-click, not causal

STREAMS["campaigns"] = {
    "label": "Campaign Performance (Media Metrics)",
    "query": (
        "SELECT f.CampaignKey, f.DateKey, f.Impressions, f.Clicks, f.CostGBP, "
        "       f.AttributedAcquisitions, f.AttributedRevenueGBP, "
        "       cmp.CampaignName, cmp.CampaignType, cmp.Objective, "
        "       d.FiscalWeekStart AS WeekStartDateKey "
        f"FROM [{T['FactCampaignDaily']}] f "
        f"JOIN [{T['DimCampaign']}] cmp ON cmp.CampaignKey = f.CampaignKey "
        f"JOIN [{T['DimDate']}] d ON d.DateKey = f.DateKey"
    ),
    "time_key": "WeekStartDateKey",
    "segment_col": "CampaignType",
    "kpis": {
        "impressions":     {"label": "Impressions",                    "severity": {"critical": 5000, "high": 2000, "medium": 500}},
        "clicks":          {"label": "Clicks",                         "severity": {"critical": 200, "high": 100, "medium": 30}},
        "cost":            {"label": "Cost GBP",                       "severity": {"critical": 500, "high": 200, "medium": 50}},
        "ctr":             {"label": "CTR (K37)",                      "severity": {"critical": 0.02, "high": 0.01, "medium": 0.005}},
        "cpc":             {"label": "CPC GBP (K38)",                  "severity": {"critical": 1.0, "high": 0.5, "medium": 0.2}},
        "attributed_cpa":  {"label": "Attributed CPA GBP (K39, R10)", "severity": {"critical": 20, "high": 10, "medium": 5}},
        "attributed_roas": {"label": "Attributed ROAS (K40, R10)",    "severity": {"critical": 2.0, "high": 1.0, "medium": 0.5}},
    },
    "actions": {
        ("impressions", "below"):     ("REACH DROP", "Impression volume fell — check budget pacing and placements (T09)"),
        ("impressions", "above"):     ("REACH SPIKE", "Impression volume spiked — check weekend uplift (+25%, T11) or budget burst"),
        ("clicks", "below"):          ("CLICK DROP", "Click volume fell"),
        ("clicks", "above"):          ("CLICK SPIKE", "Click volume surged"),
        ("cost", "below"):            ("SPEND DOWN", "Media spend dropped — check budget allocation"),
        ("cost", "above"):            ("SPEND SPIKE", "Media spend spiked — check if planned burst"),
        ("ctr", "below"):             ("CTR DROP", "Click-through rate fell — check creative fatigue or audience targeting"),
        ("ctr", "above"):             ("CTR UP", "Click-through rate improved"),
        ("cpc", "below"):             ("CPC DOWN", "Cost per click improved — good efficiency signal"),
        ("cpc", "above"):             ("CPC SPIKE", "Cost per click rose — competitive pressure or audience saturation"),
        ("attributed_cpa", "below"):  ("CPA DOWN", "Attributed CPA improved (note: last-click, R10)"),
        ("attributed_cpa", "above"):  ("CPA SPIKE", "Attributed CPA rose — check campaign efficiency (note: last-click, R10)"),
        ("attributed_roas", "below"): ("ROAS DROP", "Attributed ROAS fell (note: last-click, R10)"),
        ("attributed_roas", "above"): ("ROAS UP", "Attributed ROAS improved (note: last-click, R10)"),
    },
}

# ── Stream 7: Acquisition ────────────────────────────────────
# Tables: FactCustomerAcquisition + DimAcquisitionSource + DimDate
# KPIs: K26 CAC, K27 Days to First Order, K30 First-Order ROAS
# Note T10: Organic customers have no acquisition row — this stream only covers in-window acquisitions

STREAMS["acquisition"] = {
    "label": "Customer Acquisition",
    "query": (
        "SELECT a.CustomerKey, a.DateKey, a.CACGBP, a.DaysToFirstOrder, "
        "       a.FirstOrderValueGBP, "
        "       src.SourceName, d.FiscalWeekStart AS WeekStartDateKey "
        f"FROM [{T['FactCustomerAcquisition']}] a "
        f"JOIN [{T['DimAcquisitionSource']}] src ON src.AcquisitionSourceKey = a.AcquisitionSourceKey "
        f"JOIN [{T['DimDate']}] d ON d.DateKey = a.DateKey"
    ),
    "time_key": "WeekStartDateKey",
    "segment_col": "SourceName",
    "kpis": {
        "new_customers":       {"label": "New Customers Acquired",       "severity": {"critical": 30, "high": 15, "medium": 5}},
        "avg_cac":             {"label": "Avg CAC GBP (K26)",            "severity": {"critical": 10, "high": 5, "medium": 2}},
        "avg_days_first_order": {"label": "Avg Days to First Order (K27)", "severity": {"critical": 5, "high": 3, "medium": 1}},
        "first_order_roas":    {"label": "First-Order ROAS (K30)",       "severity": {"critical": 1.0, "high": 0.5, "medium": 0.2}},
    },
    "actions": {
        ("new_customers", "below"):        ("ACQ DROP", "Acquisition volume fell — check campaign delivery and funnel"),
        ("new_customers", "above"):        ("ACQ SURGE", "Acquisition surged — validate quality (K28 vs K29: routine builder vs coupon chaser)"),
        ("avg_cac", "below"):              ("CAC DOWN", "Acquisition cost improved"),
        ("avg_cac", "above"):              ("CAC SPIKE", "Acquisition cost rose — check source efficiency"),
        ("avg_days_first_order", "below"): ("ACTIVATION FAST", "Faster first orders — funnel friction reduced"),
        ("avg_days_first_order", "above"): ("ACTIVATION SLOW", "Slower first orders — check onboarding and incentives"),
        ("first_order_roas", "below"):     ("ROAS DROP", "First-order payback worsened"),
        ("first_order_roas", "above"):     ("ROAS UP", "First-order payback improved"),
    },
}

# ── Stream 8: Loyalty ────────────────────────────────────────
# Tables: FactLoyaltyEvent + DimDate
# KPIs: K43 Net Points, K44 Redemption Ratio
# Rule R14: Redemptions stored as negative points

STREAMS["loyalty"] = {
    "label": "Loyalty Program (Points Ledger)",
    "query": (
        "SELECT le.CustomerKey, le.DateKey, le.Points, le.EventType, "
        "       d.FiscalWeekStart AS WeekStartDateKey "
        f"FROM [{T['FactLoyaltyEvent']}] le "
        f"JOIN [{T['DimDate']}] d ON d.DateKey = le.DateKey"
    ),
    "time_key": "WeekStartDateKey",
    "segment_col": None,
    "kpis": {
        "points_earned":      {"label": "Points Earned",               "severity": {"critical": 5000, "high": 2000, "medium": 500}},
        "points_redeemed":    {"label": "Points Redeemed (abs)",       "severity": {"critical": 3000, "high": 1500, "medium": 300}},
        "net_points":         {"label": "Net Points Balance (K43)",    "severity": {"critical": 5000, "high": 2000, "medium": 500}},
        "redemption_ratio":   {"label": "Redemption Ratio (K44)",      "severity": {"critical": 0.30, "high": 0.15, "medium": 0.05}},
    },
    "actions": {
        ("points_earned", "below"):    ("EARN DROP", "Points earned fell — fewer transactions or lower baskets"),
        ("points_earned", "above"):    ("EARN SURGE", "Points earned surged — check if festive 2x points policy (T07)"),
        ("points_redeemed", "below"):  ("REDEEM DROP", "Redemptions fell — customers hoarding or disengaged"),
        ("points_redeemed", "above"):  ("REDEEM SPIKE", "Redemptions spiked — check promo triggers or tier thresholds"),
        ("net_points", "below"):       ("LIABILITY DROP", "Net points balance dropped — high redemption wave"),
        ("net_points", "above"):       ("LIABILITY UP", "Points liability growing — plan for future redemptions"),
        ("redemption_ratio", "below"): ("LOW REDEEM", "Redemption ratio low — engagement concern"),
        ("redemption_ratio", "above"): ("HIGH REDEEM", "Redemption ratio high — check if promo-driven breakage"),
    },
}

# ── Stream 9: Promotions ─────────────────────────────────────
# Tables: FactPromotionExposure + DimPromotion + DimCustomer
# KPIs: K31 Redemption Rate, K32-style spend lift
# Rule R05: Incrementality MUST use Treated-vs-Holdout DiD, not redemption alone

STREAMS["promotions"] = {
    "label": "Promotion Performance (Test/Control)",
    "query": (
        "SELECT e.PromotionKey, e.CustomerKey, e.ExposureGroup, "
        "       e.RedeemedFlag, e.InPeriodSpendGBP, e.PrePeriod28dSpendGBP, "
        "       e.PostPeriod28dSpendGBP, "
        "       pr.PromoName, pr.PromoType, pr.FundingSource, "
        "       c.BehaviorSegment "
        f"FROM [{T['FactPromotionExposure']}] e "
        f"JOIN [{T['DimPromotion']}] pr ON pr.PromotionKey = e.PromotionKey "
        f"JOIN [{T['DimCustomer']}] c ON c.CustomerKey = e.CustomerKey AND c.IsCurrent = 1"
    ),
    "time_key": None,
    "segment_col": "PromoName",
    "kpis": {
        "redemption_rate":      {"label": "Redemption Rate (K31)",            "severity": {"critical": 0.20, "high": 0.10, "medium": 0.05}},
        "treated_spend_lift":   {"label": "Treated In-Period Spend Lift GBP", "severity": {"critical": 50, "high": 25, "medium": 10}},
        "subsidy_share":        {"label": "Deal Seeker Redemption Share (K34)", "severity": {"critical": 0.30, "high": 0.15, "medium": 0.05}},
    },
    "actions": {
        ("redemption_rate", "below"):    ("LOW REDEMPTION", "Redemption rate low — check offer relevance (but redemption != incrementality, R05)"),
        ("redemption_rate", "above"):    ("HIGH REDEMPTION", "Redemption rate high — validate with DiD before claiming success (R05)"),
        ("treated_spend_lift", "below"): ("NO LIFT", "Treated spend lift near zero — possible subsidy, not incrementality (T04)"),
        ("treated_spend_lift", "above"): ("REAL LIFT", "Treated spend lift positive — validate with holdout contrast (R05)"),
        ("subsidy_share", "below"):      ("BROAD REDEMPTION", "Low Deal Seeker share — redemptions spread across segments"),
        ("subsidy_share", "above"):      ("DEAL SEEKER SUBSIDY", "Deal Seekers dominate redemptions — likely pure subsidy (T04, K33)"),
    },
}


# ============================================================
# STEP 1 — LOAD + AGGREGATE PER STREAM
# ============================================================

def _week_date(df, time_key):
    col = df[time_key]
    if pd.api.types.is_integer_dtype(col):
        df["week_date"] = pd.to_datetime(col.astype(str), format="%Y%m%d")
    else:
        df["week_date"] = pd.to_datetime(col)
    df["week_idx"] = ((df["week_date"] - df["week_date"].min()).dt.days // 7) % 4
    return df


def load_and_aggregate(stream_name, cfg):
    print(f"         Loading {cfg['label']}...")
    df = load_table(None, db_name=DB_NAME, query=cfg["query"])
    print(f"         {len(df):,} rows loaded")

    if cfg["time_key"]:
        df = _week_date(df, cfg["time_key"])

    for col in df.select_dtypes(include=["object"]).columns:
        if col.endswith("GBP") or col in ("Points", "Impressions", "Clicks", "ItemCount",
                                           "Quantity", "Trips", "DistinctCategories",
                                           "PromoSpendShare", "DaysSinceLastTrip",
                                           "ActiveFlag", "ConvertedFlag", "CartAdds",
                                           "RedeemedFlag", "CACGBP", "DaysToFirstOrder",
                                           "FirstOrderValueGBP", "MarginPct",
                                           "AttributedAcquisitions", "AttributedRevenueGBP",
                                           "PromoFlag", "InPeriodSpendGBP",
                                           "PrePeriod28dSpendGBP", "PostPeriod28dSpendGBP"):
            df[col] = pd.to_numeric(df[col], errors="coerce")

    seg_col = cfg["segment_col"]
    agg_fn = AGGREGATE_FNS.get(stream_name)
    if agg_fn is None:
        print(f"         No aggregate function for {stream_name}, skipping")
        return None, df

    weekly = agg_fn(df, seg_col)
    if seg_col:
        n_segs = weekly[seg_col].nunique()
        print(f"         {len(weekly):,} segment-week rows, {n_segs} segments")
    else:
        print(f"         {len(weekly):,} weekly rows")
    return weekly, df


# ── Aggregate functions per stream ────────────────────────────

def _agg_customer(df, seg_col):
    all_agg = df.groupby([seg_col, "week_date", "week_idx"]).agg(
        active_customers=("ActiveFlag", "sum"),
        total_spend=("SpendGBP", "sum"),
    ).reset_index()

    active = df[df["ActiveFlag"] == 1]
    if len(active) == 0:
        for k in ["spend_per_active", "avg_trips", "category_breadth", "promo_spend_share", "avg_days_since_last"]:
            all_agg[k] = np.nan
        return all_agg

    active_agg = active.groupby([seg_col, "week_date"]).agg(
        spend_per_active=("SpendGBP", "mean"),
        avg_trips=("Trips", "mean"),
        category_breadth=("DistinctCategories", "mean"),
        promo_spend_share=("PromoSpendShare", "mean"),
        avg_days_since_last=("DaysSinceLastTrip", "mean"),
    ).reset_index()

    return all_agg.merge(active_agg, on=[seg_col, "week_date"], how="left").sort_values([seg_col, "week_date"])


def _agg_transactions(df, seg_col):
    grp = [seg_col, "week_date", "week_idx"]
    weekly = df.groupby(grp).agg(
        total_revenue=("BasketValueGBP", "sum"),
        trips=("TransactionKey", "count"),
        avg_basket_value=("BasketValueGBP", "mean"),
        items_per_trip=("ItemCount", "mean"),
        _total_discount=("DiscountGBP", "sum"),
        _promo_trips=("PromoFlag", "sum"),
    ).reset_index()

    cust = df.groupby([seg_col, "week_date"])["CustomerKey"].nunique().reset_index(name="_unique_customers")
    weekly = weekly.merge(cust, on=[seg_col, "week_date"], how="left")

    weekly["trip_frequency"] = weekly["trips"] / weekly["_unique_customers"].replace(0, np.nan)
    weekly["discount_rate"] = weekly["_total_discount"] / weekly["total_revenue"].replace(0, np.nan)
    weekly["promo_penetration"] = weekly["_promo_trips"] / weekly["trips"].replace(0, np.nan)
    return weekly.sort_values(grp)


def _agg_missions(df, seg_col):
    grp = [seg_col, "week_date", "week_idx"]
    weekly = df.groupby(grp).agg(
        mission_trips=("TransactionKey", "count"),
        mission_revenue=("BasketValueGBP", "sum"),
    ).reset_index()
    weekly["mission_abv"] = weekly["mission_revenue"] / weekly["mission_trips"].replace(0, np.nan)
    return weekly.sort_values(grp)


def _agg_category(df, seg_col):
    grp = [seg_col, "week_date", "week_idx"]
    weekly = df.groupby(grp).agg(
        category_revenue=("LineRevenueGBP", "sum"),
        _line_discount=("LineDiscountGBP", "sum"),
        _total_qty=("Quantity", "sum"),
    ).reset_index()

    margin_df = df.copy()
    margin_df["_margin_contrib"] = margin_df["LineRevenueGBP"] * margin_df["MarginPct"] - margin_df["LineDiscountGBP"]
    margin_weekly = margin_df.groupby(grp)["_margin_contrib"].sum().reset_index(name="gross_margin")
    weekly = weekly.merge(margin_weekly, on=grp, how="left")

    weekly["avg_unit_price"] = weekly["category_revenue"] / weekly["_total_qty"].replace(0, np.nan)
    return weekly.sort_values(grp)


def _agg_sessions(df, seg_col):
    # Aggregate at overall level (no segment) for conversion/abandonment
    df["_has_cart"] = (df["CartAdds"] > 0).astype(int)
    grp = ["week_date", "week_idx"]
    weekly = df.groupby(grp).agg(
        total_sessions=("SessionKey", "count"),
        _converted=("ConvertedFlag", "sum"),
        _cart_sessions=("_has_cart", "sum"),
    ).reset_index()
    weekly["conversion_rate"] = weekly["_converted"] / weekly["total_sessions"].replace(0, np.nan)

    cart_df = df[df["CartAdds"] > 0]
    if len(cart_df) > 0:
        cart_weekly = cart_df.groupby(grp).agg(
            _cart_converted=("ConvertedFlag", "sum"),
            _cart_total=("SessionKey", "count"),
        ).reset_index()
        weekly = weekly.merge(cart_weekly, on=grp, how="left")
        weekly["cart_abandon_rate"] = 1 - (weekly["_cart_converted"] / weekly["_cart_total"].replace(0, np.nan))
    else:
        weekly["cart_abandon_rate"] = np.nan

    # No per-segment detection for sessions (ExitStage is an outcome, not a segment)
    weekly[seg_col] = "ALL"
    return weekly.sort_values(grp)


def _agg_campaigns(df, seg_col):
    grp = [seg_col, "week_date", "week_idx"]
    weekly = df.groupby(grp).agg(
        impressions=("Impressions", "sum"),
        clicks=("Clicks", "sum"),
        cost=("CostGBP", "sum"),
        _acq=("AttributedAcquisitions", "sum"),
        _rev=("AttributedRevenueGBP", "sum"),
    ).reset_index()
    weekly["ctr"] = weekly["clicks"] / weekly["impressions"].replace(0, np.nan)
    weekly["cpc"] = weekly["cost"] / weekly["clicks"].replace(0, np.nan)
    weekly["attributed_cpa"] = weekly["cost"] / weekly["_acq"].replace(0, np.nan)
    weekly["attributed_roas"] = weekly["_rev"] / weekly["cost"].replace(0, np.nan)
    return weekly.sort_values(grp)


def _agg_acquisition(df, seg_col):
    grp = [seg_col, "week_date", "week_idx"]
    weekly = df.groupby(grp).agg(
        new_customers=("CustomerKey", "count"),
        avg_cac=("CACGBP", "mean"),
        avg_days_first_order=("DaysToFirstOrder", "mean"),
        _total_first_val=("FirstOrderValueGBP", "sum"),
        _total_cac=("CACGBP", "sum"),
    ).reset_index()
    weekly["first_order_roas"] = weekly["_total_first_val"] / weekly["_total_cac"].replace(0, np.nan)
    return weekly.sort_values(grp)


def _agg_loyalty(df, seg_col):
    # R14: Redemptions stored as negative points
    grp = ["week_date", "week_idx"]
    df["_earned"] = df["Points"].clip(lower=0)
    df["_redeemed"] = df["Points"].clip(upper=0).abs()

    weekly = df.groupby(grp).agg(
        points_earned=("_earned", "sum"),
        points_redeemed=("_redeemed", "sum"),
        net_points=("Points", "sum"),
    ).reset_index()
    weekly["redemption_ratio"] = weekly["points_redeemed"] / weekly["points_earned"].replace(0, np.nan)
    weekly[seg_col if seg_col else "_seg"] = "ALL"
    if not seg_col:
        weekly["_seg"] = "ALL"
    return weekly.sort_values(grp)


def _agg_promotions(df, seg_col):
    # Per-promotion aggregate (not time-series — snapshot per promo)
    rows = []
    for promo, pdf in df.groupby("PromoName"):
        treated = pdf[pdf["ExposureGroup"] == "Treated"]
        holdout = pdf[pdf["ExposureGroup"] == "Holdout"]

        redeem_rate = treated["RedeemedFlag"].mean() if len(treated) > 0 else np.nan
        treated_lift = (treated["InPeriodSpendGBP"] - treated["PrePeriod28dSpendGBP"]).mean() if len(treated) > 0 else np.nan
        holdout_lift = (holdout["InPeriodSpendGBP"] - holdout["PrePeriod28dSpendGBP"]).mean() if len(holdout) > 0 else np.nan

        deal_seekers = treated[treated["BehaviorSegment"] == "Deal Seeker"]
        subsidy = (deal_seekers["RedeemedFlag"].sum() / treated["RedeemedFlag"].sum()) if treated["RedeemedFlag"].sum() > 0 else np.nan

        promo_type = pdf["PromoType"].iloc[0] if len(pdf) > 0 else "?"
        funding = pdf["FundingSource"].iloc[0] if "FundingSource" in pdf.columns and len(pdf) > 0 else "?"

        rows.append({
            "PromoName": promo,
            "PromoType": promo_type,
            "FundingSource": funding,
            "treated_n": len(treated),
            "holdout_n": len(holdout),
            "redemption_rate": redeem_rate,
            "treated_spend_lift": treated_lift,
            "holdout_spend_lift": holdout_lift,
            "did_lift": (treated_lift - holdout_lift) if pd.notna(treated_lift) and pd.notna(holdout_lift) else np.nan,
            "subsidy_share": subsidy,
            "post_period_did": (
                (treated["PostPeriod28dSpendGBP"] - treated["PrePeriod28dSpendGBP"]).mean() -
                (holdout["PostPeriod28dSpendGBP"] - holdout["PrePeriod28dSpendGBP"]).mean()
            ) if len(treated) > 0 and len(holdout) > 0 else np.nan,
        })

    return pd.DataFrame(rows)


AGGREGATE_FNS = {
    "customer_behavior": _agg_customer,
    "transactions": _agg_transactions,
    "missions": _agg_missions,
    "category": _agg_category,
    "sessions": _agg_sessions,
    "campaigns": _agg_campaigns,
    "acquisition": _agg_acquisition,
    "loyalty": _agg_loyalty,
    "promotions": _agg_promotions,
}


# ============================================================
# STEP 2 — DETECTION (time-series streams)
# ============================================================

def run_detection(weekly, stream_name, cfg, run_id):
    if stream_name == "promotions":
        return _detect_promotions(weekly, cfg, run_id)

    seg_col = cfg["segment_col"]
    max_date = weekly["week_date"].max()
    cutoff = max_date - timedelta(weeks=DETECTION["baseline_weeks"])

    gold = []
    stats = {"processed": 0, "skipped": 0}

    if seg_col and seg_col in weekly.columns:
        groups = weekly.groupby(seg_col)
    else:
        weekly["_seg"] = "ALL"
        groups = weekly.groupby("_seg")
        seg_col = "_seg"

    for segment, seg_df in groups:
        window = seg_df[seg_df["week_date"] >= cutoff].copy()

        for kpi_name, kpi_cfg in cfg["kpis"].items():
            if kpi_name not in window.columns:
                stats["skipped"] += 1
                continue
            s = window.sort_values("week_date").reset_index(drop=True)
            values = s[kpi_name].values.astype(float)
            period = s["week_idx"].values.astype(int) if "week_idx" in s.columns else np.zeros(len(s), dtype=int)
            dates = s["week_date"].values

            result = detect_anomalies(
                values, period,
                k=DETECTION["k"],
                eval_window=DETECTION["eval_window"],
                min_periods=DETECTION["min_periods"],
                trend_window=DETECTION["trend_window"],
                severity_thresholds=kpi_cfg["severity"],
                severity_is_lakhs=False,
            )

            if result["skipped"]:
                stats["skipped"] += 1
                continue
            stats["processed"] += 1

            for a in result["anomalies"]:
                idx = a.pop("idx")
                period_date = pd.Timestamp(dates[idx])
                aid = f"{run_id}|{stream_name}|{kpi_name}|{segment}|{period_date.strftime('%Y-%m-%d')}"

                action_key = (kpi_name, a["direction"])
                action, reason = cfg["actions"].get(action_key, ("REVIEW", "unusual pattern"))

                gold.append({
                    "anomaly_id": hashlib.md5(aid.encode()).hexdigest(),
                    "run_id": run_id,
                    "detected_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
                    "stream": stream_name,
                    "metric_name": kpi_name,
                    "metric_label": kpi_cfg["label"],
                    "metric_grain": "weekly",
                    "segment_dim": cfg["segment_col"] or "ALL",
                    "segment_value": str(segment),
                    "period_start": period_date.strftime("%Y-%m-%d"),
                    "period_end": (period_date + timedelta(days=6)).strftime("%Y-%m-%d"),
                    "observed_value": a["observed_value"],
                    "expected_value": a["expected_value"],
                    "lower_bound": a["lower_bound"],
                    "upper_bound": a["upper_bound"],
                    "deviation_abs": a["deviation_abs"],
                    "deviation_pct": a["deviation_pct"],
                    "deviation_score": a["deviation_score"],
                    "direction": a["direction"],
                    "severity": a["severity"],
                    "action": action,
                    "reason": reason,
                    "method": DETECTION["method"],
                    "baseline_window": f"{DETECTION['baseline_weeks']}w",
                    "status": "new",
                })

    print(f"         [{stream_name}] Processed: {stats['processed']:,} | Skipped: {stats['skipped']:,} | Anomalies: {len(gold):,}")
    return gold, stats


def _detect_promotions(promo_df, cfg, run_id):
    gold = []
    for _, row in promo_df.iterrows():
        promo = row["PromoName"]
        for kpi_name, kpi_cfg in cfg["kpis"].items():
            val = row.get(kpi_name)
            if pd.isna(val):
                continue
            thresholds = kpi_cfg["severity"]
            abs_val = abs(val)
            if abs_val >= thresholds["critical"]:
                severity = "CRITICAL"
            elif abs_val >= thresholds["high"]:
                severity = "HIGH"
            elif abs_val >= thresholds["medium"]:
                severity = "MEDIUM"
            else:
                continue

            direction = "above" if val > 0 else "below"
            if kpi_name == "subsidy_share":
                direction = "above" if val > 0.5 else "below"

            action_key = (kpi_name, direction)
            action, reason = cfg["actions"].get(action_key, ("REVIEW", "unusual pattern"))

            aid = f"{run_id}|promotions|{kpi_name}|{promo}"
            gold.append({
                "anomaly_id": hashlib.md5(aid.encode()).hexdigest(),
                "run_id": run_id,
                "detected_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
                "stream": "promotions",
                "metric_name": kpi_name,
                "metric_label": kpi_cfg["label"],
                "metric_grain": "per_promotion",
                "segment_dim": "PromoName",
                "segment_value": promo,
                "period_start": "N/A",
                "period_end": "N/A",
                "observed_value": round(val, 4),
                "expected_value": None,
                "lower_bound": None,
                "upper_bound": None,
                "deviation_abs": abs_val,
                "deviation_pct": None,
                "deviation_score": min(100, int(abs_val / thresholds["medium"] * 50)),
                "direction": direction,
                "severity": severity,
                "action": action,
                "reason": reason,
                "promo_type": row.get("PromoType", "?"),
                "funding_source": row.get("FundingSource", "?"),
                "treated_n": int(row.get("treated_n", 0)),
                "holdout_n": int(row.get("holdout_n", 0)),
                "did_lift": round(row.get("did_lift", 0), 2) if pd.notna(row.get("did_lift")) else None,
                "post_period_did": round(row.get("post_period_did", 0), 2) if pd.notna(row.get("post_period_did")) else None,
                "method": "threshold",
                "baseline_window": "N/A",
                "status": "new",
            })

    print(f"         [promotions] Flagged: {len(gold):,}")
    return gold, {"processed": len(promo_df), "skipped": 0}


# ============================================================
# STEP 3 — BUSINESS EVENT ATTRIBUTION (R13)
# ============================================================

def event_attribution(gold_rows):
    if not gold_rows:
        return gold_rows
    ts_rows = [r for r in gold_rows if r.get("period_start") not in (None, "N/A")]
    if not ts_rows:
        for r in gold_rows:
            r["event_summary"] = ""
        return gold_rows

    try:
        conn = get_connection(db_name=DB_NAME)
        cursor = conn.cursor()
        min_date = min(r["period_start"] for r in ts_rows)
        max_date = max(r["period_end"] for r in ts_rows)
        min_key = int(pd.Timestamp(min_date).strftime("%Y%m%d")) - 14
        max_key = int(pd.Timestamp(max_date).strftime("%Y%m%d")) + 14

        cursor.execute(
            "SELECT DateKey, EventClass, Domain, EntityName, OldValue, NewValue, Note "
            f"FROM [{T['FactBusinessEvent']}] WHERE DateKey BETWEEN ? AND ? ORDER BY DateKey",
            (min_key, max_key),
        )
        events = [{"date_key": r[0], "event_class": r[1], "domain": r[2],
                    "entity": r[3], "old_value": r[4], "new_value": r[5], "note": r[6]}
                   for r in cursor.fetchall()]
        conn.close()
        print(f"         {len(events)} business events loaded for attribution")

        attributed = 0
        for r in gold_rows:
            if r.get("period_start") in (None, "N/A"):
                r["event_summary"] = ""
                continue
            anom_s = int(pd.Timestamp(r["period_start"]).strftime("%Y%m%d"))
            anom_e = int(pd.Timestamp(r["period_end"]).strftime("%Y%m%d"))
            nearby = [e for e in events if anom_s - 14 <= e["date_key"] <= anom_e + 14]
            if nearby:
                r["event_summary"] = "; ".join(
                    f"{e['event_class']}: {e['entity']} ({e['note']})" for e in nearby[:3])
                attributed += 1
            else:
                r["event_summary"] = ""
        print(f"         Attributed {attributed:,} anomalies to business events")

    except Exception as e:
        print(f"         Event attribution skipped: {e}")
        for r in gold_rows:
            r["event_summary"] = r.get("event_summary", "")

    return gold_rows


# ============================================================
# STEP 4 — LLM ENRICHMENT
# ============================================================

CMO_SYSTEM_PROMPT = (
    "You are a customer analytics strategist for a UK grocery retailer (CogitX). "
    "Given an anomaly detected in weekly customer/transaction/campaign data, write 1-2 sentences: "
    "what likely caused it and what the CMO should investigate or act on. "
    "Reference the specific stream, segment, metric, and numbers. "
    "Key tribal knowledge to consider: "
    "(T01) Fresh Produce +12% price rise on 2026-01-15 broke Habitual Weekly habits — cadence stretched from 7 to 13 days, baskets dropped 22%. "
    "(T02) October 2025 snacks stockout (13-26th) caused beverage substitution — don't read as demand shift. "
    "(T04) TPR-BEV-REALLIFT was truly incremental (+96 GBP DiD); TPR-SNK-DEALHUNT was pure subsidy (0 DiD, Deal Seeker concentrated). "
    "(T06) Stock-Up mission loss is the first churn signal — drifting customers lose big baskets before recency shows churn. "
    "(T07) December festive 2x loyalty points on weekends — point totals exceeding spend are policy, not error. "
    "(R05) Never claim incrementality from redemption rate alone — always require Treated-vs-Holdout DiD. "
    "(R10) FactCampaignDaily metrics are platform-attributed (last-click), not incremental. "
    "No filler. No bullet points."
)


def _format_cmo_message(r):
    event_ctx = f"\nNearby events: {r.get('event_summary')}" if r.get("event_summary") else ""
    extra = ""
    if r.get("stream") == "promotions":
        extra = (f"\nPromo type: {r.get('promo_type', '?')} | Funding: {r.get('funding_source', '?')}"
                 f"\nTreated: {r.get('treated_n', '?')} | Holdout: {r.get('holdout_n', '?')}"
                 f"\nDiD lift: {r.get('did_lift', '?')} GBP | Post-period DiD: {r.get('post_period_did', '?')} GBP")
    return (
        f"Stream: {r.get('stream', '?')} | Segment: {r.get('segment_dim', '?')}={r.get('segment_value', '?')}\n"
        f"Week: {r.get('period_start', '?')} to {r.get('period_end', '?')}\n"
        f"KPI: {r.get('metric_label', '?')}\n"
        f"Observed: {r.get('observed_value', '?')} vs Expected: {r.get('expected_value', '?')} "
        f"({r.get('direction', '?')}, {r.get('severity', '?')}, score {r.get('deviation_score', '?')})\n"
        f"Action: {r.get('action', '?')} — {r.get('reason', '?')}"
        f"{extra}{event_ctx}"
    )


def llm_enrich(enriched):
    return enrich_with_llm(enriched, CMO_SYSTEM_PROMPT, _format_cmo_message)


# ============================================================
# STEP 5 — SAVE
# ============================================================

def save_results(gold_rows, all_stats, run_id):
    # File saving removed — results go to the database only.
    sev, dirs, kpis, actions, streams, segs = {}, {}, {}, {}, {}, {}
    for r in gold_rows:
        sev[r["severity"]] = sev.get(r["severity"], 0) + 1
        dirs[r["direction"]] = dirs.get(r["direction"], 0) + 1
        kpis[r["metric_name"]] = kpis.get(r["metric_name"], 0) + 1
        actions[r.get("action", "?")] = actions.get(r.get("action", "?"), 0) + 1
        streams[r["stream"]] = streams.get(r["stream"], 0) + 1
        segs[r["segment_value"]] = segs.get(r["segment_value"], 0) + 1

    return {
        "run_id": run_id,
        "timestamp": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "anomalies_found": len(gold_rows),
        "streams_run": list(all_stats.keys()),
        "stats_per_stream": {k: {"processed": v["processed"], "skipped": v["skipped"]}
                             for k, v in all_stats.items()},
        "by_severity": sev,
        "by_direction": dirs,
        "by_kpi": kpis,
        "by_action": actions,
        "by_stream": streams,
        "by_segment": segs,
    }


# ============================================================
# MAIN
# ============================================================

ALL_STREAM_NAMES = list(STREAMS.keys())

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-llm", action="store_true", help="Skip LLM enrichment")
    parser.add_argument("--stream", action="append", default=None,
                        help="Run specific stream(s) only. Can repeat: --stream X --stream Y")
    parser.add_argument("--list-streams", action="store_true", help="List available streams and exit")
    args = parser.parse_args()

    if args.list_streams:
        print("Available streams:")
        for name, cfg in STREAMS.items():
            print(f"  {name:25s} — {cfg['label']}")
        exit(0)

    selected = args.stream or ALL_STREAM_NAMES
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S")

    print(f"{'=' * 60}")
    print(f"  CMO Customer Anomaly Detection Pipeline — Run {run_id}")
    print(f"  Streams: {', '.join(selected)}")
    print(f"{'=' * 60}")

    all_gold = []
    all_stats = {}

    for stream_name in selected:
        if stream_name not in STREAMS:
            print(f"\n  Unknown stream '{stream_name}'. Use --list-streams to see options.")
            continue

        cfg = STREAMS[stream_name]
        print(f"\n{'─' * 60}")
        print(f"  Stream: {stream_name} — {cfg['label']}")
        print(f"{'─' * 60}")

        try:
            print(f"\n  [Load] ...")
            weekly, raw_df = load_and_aggregate(stream_name, cfg)

            if weekly is None or len(weekly) == 0:
                print(f"         No data — skipping")
                continue

            if stream_name in ("customer_behavior",) and raw_df is not None:
                print(f"\n  [DQ] Running data quality checks...")
                dq = run_quality_checks(raw_df, label=f"{stream_name} — {run_id}", save_dir=OUTPUT_DIR)
                if dq.failed > 0:
                    print(f"         {dq.failed} issues found — continuing.\n")

            print(f"\n  [Detect] k={DETECTION['k']}, baseline={DETECTION['baseline_weeks']}w ...")
            gold, stats = run_detection(weekly, stream_name, cfg, run_id)
            all_gold.extend(gold)
            all_stats[stream_name] = stats

        except Exception as e:
            print(f"\n         ERROR in stream '{stream_name}': {e}")
            print(f"         Skipping to next stream.\n")
            continue

    if all_gold:
        all_gold.sort(key=lambda x: x.get("deviation_score", 0), reverse=True)

        print(f"\n{'─' * 60}")
        print(f"  [Attribution] Matching anomalies to FactBusinessEvent (R13)...")
        all_gold = event_attribution(all_gold)

        if not args.no_llm:
            print(f"\n  [LLM] Generating recommendations ({len(all_gold)} anomalies)...")
            all_gold = llm_enrich(all_gold)
        else:
            for r in all_gold:
                r["llm_recommendation"] = ""

        print(f"\n  [Save] Writing results...")
        summary = save_results(all_gold, all_stats, run_id)
    else:
        print("\n  No anomalies found across any stream.")
        summary = {"anomalies_found": 0}

    print(f"\n{'=' * 60}")
    print(f"  Done. {summary.get('anomalies_found', 0)} anomalies across {len(all_stats)} streams")
    for s, st in all_stats.items():
        count = sum(1 for r in all_gold if r["stream"] == s)
        print(f"    {s:25s}: {count} anomalies")
    print(f"  Saved to cmo_anomalies_{run_id}.*")
    print(f"{'=' * 60}")
