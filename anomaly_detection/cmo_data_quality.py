"""
CMO data quality checks for CogitX_Customer360_DW.
Primary checks run on the customer_behavior stream (FactCustomerWeekSnapshot + DimCustomer).
Vocabulary checks validate conformed dimension values per the semantic layer.
"""

import pandas as pd
import numpy as np
from shared.data_quality import (
    Report, check_required_columns, check_dtypes, check_nulls,
    check_cardinality, check_duplicates,
)


# ── Expected columns per key table ───────────────────────────

SNAPSHOT_COLS = [
    "CustomerKey", "WeekStartDateKey", "SpendGBP", "Trips",
    "ActiveFlag", "DistinctCategories", "PromoSpendShare",
    "DaysSinceLastTrip", "BehaviorSegment", "LifecycleStage",
]

EXPECTED_DTYPES = {
    "SpendGBP": "numeric",
    "Trips": "numeric",
    "ActiveFlag": "numeric",
    "DistinctCategories": "numeric",
    "PromoSpendShare": "numeric",
    "DaysSinceLastTrip": "numeric",
    "BehaviorSegment": "string",
    "LifecycleStage": "string",
    "BasketValueGBP": "numeric",
    "ItemCount": "numeric",
    "DiscountGBP": "numeric",
    "PromoFlag": "numeric",
    "LineRevenueGBP": "numeric",
    "LineDiscountGBP": "numeric",
    "Impressions": "numeric",
    "Clicks": "numeric",
    "CostGBP": "numeric",
    "CACGBP": "numeric",
    "Points": "numeric",
    "RedeemedFlag": "numeric",
}

NULL_THRESHOLDS = {
    "CustomerKey": 0.0,
    "WeekStartDateKey": 0.0,
    "SpendGBP": 0.05,
    "Trips": 0.05,
    "ActiveFlag": 0.0,
    "BehaviorSegment": 0.0,
}

# ── Conformed dimension vocabularies (Section 3) ─────────────

VALID_SEGMENTS = {"Habitual Weekly", "Routine Builder", "Deal Seeker", "At Risk", "Occasional"}
VALID_LIFECYCLE = {"New", "Active", "Lapsing", "Churned"}
VALID_LOYALTY_TIER = {"Bronze", "Silver", "Gold"}
VALID_MISSIONS = {"Stock-Up", "Top-Up", "Urgent Need", "Occasion / Event", "Deal Hunt"}
VALID_CHANNELS = {"Store", "Web", "App"}
VALID_PROMO_TYPES = {"TPR", "Coupon", "BOGO", "LoyaltyBonus"}
VALID_FUNDING = {"Supplier", "Retailer", "Joint"}
VALID_CAMPAIGN_OBJ = {"Acquisition", "Retention", "Winback", "Awareness"}
VALID_CAMPAIGN_TYPE = {"Search", "Social", "Email", "Display"}
VALID_EXPOSURE_GROUP = {"Treated", "Holdout"}
VALID_EVENT_ACTION = {"view", "wishlist_add", "cart_add", "cart_remove"}
VALID_EXIT_STAGE = {"Browse", "Cart", "Checkout", "Order"}
VALID_EVENT_CLASS = {"PriceChange", "StockOut", "StockOutResolved", "PromoStart",
                     "PromoEnd", "CampaignLaunch", "PolicyChange"}


def _check_vocab(df, report, col, valid_set, label=None):
    if col not in df.columns:
        return
    actual = set(df[col].dropna().unique())
    unknown = actual - valid_set
    lbl = label or col
    if unknown:
        report.log("WARN", f"{lbl} vocabulary", f"unexpected values: {unknown}")
    else:
        report.log("PASS", f"{lbl} vocabulary", f"all {len(actual)} values valid")


def check_spend_non_negative(df, report):
    if "SpendGBP" not in df.columns:
        return
    neg = (pd.to_numeric(df["SpendGBP"], errors="coerce") < 0).sum()
    if neg > 0:
        report.log("FAIL", "SpendGBP non-negative", f"{neg:,} negative values")
    else:
        report.log("PASS", "SpendGBP non-negative", "all values >= 0")


def check_promo_share_range(df, report):
    if "PromoSpendShare" not in df.columns:
        return
    col = pd.to_numeric(df["PromoSpendShare"], errors="coerce").dropna()
    out = ((col < 0) | (col > 1)).sum()
    if out > 0:
        report.log("FAIL", "PromoSpendShare range [0,1]", f"{out:,} values outside range")
    else:
        report.log("PASS", "PromoSpendShare range [0,1]", f"all {len(col):,} values in range")


def check_active_flag_binary(df, report):
    if "ActiveFlag" not in df.columns:
        return
    vals = pd.to_numeric(df["ActiveFlag"], errors="coerce").dropna().unique()
    non_binary = [v for v in vals if v not in (0, 1, 0.0, 1.0)]
    if non_binary:
        report.log("FAIL", "ActiveFlag binary", f"non-binary values: {non_binary[:5]}")
    else:
        report.log("PASS", "ActiveFlag binary", "all values 0 or 1")


def check_week_key_format(df, report):
    if "WeekStartDateKey" not in df.columns:
        return
    sample = df["WeekStartDateKey"].dropna().head(100)
    try:
        pd.to_datetime(sample.astype(int).astype(str), format="%Y%m%d")
        report.log("PASS", "WeekStartDateKey format", "valid yyyymmdd integers")
    except Exception as e:
        report.log("FAIL", "WeekStartDateKey format", f"cannot parse as yyyymmdd: {e}")


def check_week_range(df, report):
    if "WeekStartDateKey" not in df.columns:
        return
    dates = pd.to_datetime(df["WeekStartDateKey"].astype(int).astype(str), format="%Y%m%d")
    span_days = (dates.max() - dates.min()).days
    weeks = span_days // 7
    if weeks < 12:
        report.log("WARN", "Data span", f"only {weeks} weeks — need >=12 for reliable detection")
    else:
        report.log("PASS", "Data span", f"{weeks} weeks ({dates.min().date()} to {dates.max().date()})")


def check_scd2_coverage(df, report):
    """R01: DimCustomer IsCurrent=1 should be pre-filtered. Check no duplicates on CustomerKey."""
    if "CustomerKey" not in df.columns or "WeekStartDateKey" not in df.columns:
        return
    dup_ratio = df.duplicated(subset=["CustomerKey", "WeekStartDateKey"], keep=False).mean()
    if dup_ratio > 0.01:
        report.log("WARN", "SCD2 duplicate check (R01)",
                    f"{dup_ratio:.1%} duplicate CustomerKey x Week rows — verify IsCurrent=1 filter")
    else:
        report.log("PASS", "SCD2 duplicate check (R01)", "no significant duplicates")


def run_quality_checks(df, label="CMO DQ", save_dir=None):
    print(f"\n  -- Data Quality: {label} ({len(df):,} rows) --")
    report = Report()

    check_required_columns(df, report, SNAPSHOT_COLS)

    present_dtypes = {k: v for k, v in EXPECTED_DTYPES.items() if k in df.columns}
    check_dtypes(df, report, present_dtypes)

    present_nulls = {k: v for k, v in NULL_THRESHOLDS.items() if k in df.columns}
    check_nulls(df, report, present_nulls)

    cardinality = {}
    if "BehaviorSegment" in df.columns:
        cardinality["BehaviorSegment"] = (3, 10)
    if "LifecycleStage" in df.columns:
        cardinality["LifecycleStage"] = (2, 8)
    if cardinality:
        check_cardinality(df, report, cardinality)

    check_duplicates(df, report, ["CustomerKey", "WeekStartDateKey"])

    # Vocabulary checks for all conformed dimensions
    _check_vocab(df, report, "BehaviorSegment", VALID_SEGMENTS)
    _check_vocab(df, report, "LifecycleStage", VALID_LIFECYCLE)
    _check_vocab(df, report, "LoyaltyTier", VALID_LOYALTY_TIER)
    _check_vocab(df, report, "MissionName", VALID_MISSIONS)
    _check_vocab(df, report, "ChannelName", VALID_CHANNELS)
    _check_vocab(df, report, "PromoType", VALID_PROMO_TYPES)
    _check_vocab(df, report, "FundingSource", VALID_FUNDING)
    _check_vocab(df, report, "Objective", VALID_CAMPAIGN_OBJ, "CampaignObjective")
    _check_vocab(df, report, "CampaignType", VALID_CAMPAIGN_TYPE)
    _check_vocab(df, report, "ExposureGroup", VALID_EXPOSURE_GROUP)
    _check_vocab(df, report, "EventAction", VALID_EVENT_ACTION)
    _check_vocab(df, report, "ExitStage", VALID_EXIT_STAGE)
    _check_vocab(df, report, "EventClass", VALID_EVENT_CLASS)

    # Value range checks
    check_spend_non_negative(df, report)
    check_promo_share_range(df, report)
    check_active_flag_binary(df, report)
    check_week_key_format(df, report)
    check_week_range(df, report)
    check_scd2_coverage(df, report)

    sep = "-" * 60
    print(f"\n{sep}")
    print(f"  TOTAL: {report.passed} passed, {report.failed} failed, {report.warned} warnings")
    result = "PASSED" if report.failed == 0 else "FAILED"
    icon = "+" if report.failed == 0 else "x"
    print(f"  {icon} DATA QUALITY: {result}" + (f" ({report.failed} issues)" if report.failed else ""))
    print(sep)

    if save_dir:
        report.save(save_dir, prefix="cmo_dq")

    return report
