"""
CFO Data Quality Checks — validates trial balance data before anomaly detection.

Checks: required columns, dtypes, nulls, Revenue non-negative constraint,
duplicate aggregation keys, cardinality, financial year format, segment coverage.
"""

import os
from datetime import datetime

import pandas as pd
import numpy as np

from shared.data_quality import (
    Report,
    check_required_columns,
    check_dtypes,
    check_nulls,
    check_cardinality,
    check_duplicates,
)


REQUIRED_COLUMNS = [
    "MIS_Location_Name", "PnL_Group", "Fin_year",
    "Month_Number", "Qtr", "Closing_Balance_ftm",
]

EXPECTED_DTYPES = {
    "MIS_Location_Name":    "string",
    "PnL_Group":            "string",
    "Fin_year":             "string",
    "Closing_Balance_ftm":  "numeric",
    "Month_Number":         "numeric",
}

NULL_THRESHOLDS = {
    "MIS_Location_Name":    0.0,
    "PnL_Group":            0.0,
    "Fin_year":             0.0,
    "Month_Number":         0.01,
    "Qtr":                  0.01,
    "Closing_Balance_ftm":  0.05,
}

CARDINALITY_CHECKS = {
    "MIS_Location_Name": (2, 200),
    "PnL_Group": (2, 50),
    "Fin_year": (1, 20),
}

DUP_COLS = ["MIS_Location_Name", "PnL_Group", "Fin_year", "Month_Number"]

REVENUE_PNL_GROUPS = ["Revenue", "Revenue from Operations"]


# ── CFO-specific checks ───────────────────────────────────────


def check_revenue_non_negative(df, report):
    if "PnL_Group" not in df.columns or "Closing_Balance_ftm" not in df.columns:
        return

    values = pd.to_numeric(df["Closing_Balance_ftm"], errors="coerce")
    revenue_mask = df["PnL_Group"].str.lower().str.contains(
        "|".join(g.lower() for g in REVENUE_PNL_GROUPS), na=False
    )

    if not revenue_mask.any():
        report.log("WARN", "Revenue non-negative", "no Revenue PnL groups found in data")
        return

    revenue_vals = values[revenue_mask]
    neg_count = (revenue_vals < 0).sum()
    total_revenue = revenue_mask.sum()

    if neg_count > 0:
        neg_pct = neg_count / total_revenue * 100
        neg_rows = df[revenue_mask & (values < 0)]
        sample_props = neg_rows["MIS_Location_Name"].unique()[:3]
        sample_years = neg_rows["Fin_year"].unique()[:3]
        report.log("FAIL", "Revenue non-negative",
                    f"{neg_count:,} negative Revenue rows ({neg_pct:.1f}%) — "
                    f"properties: {list(sample_props)}, years: {list(sample_years)}")
    else:
        report.log("PASS", "Revenue non-negative",
                    f"all {total_revenue:,} Revenue rows are non-negative")


def check_closing_balance_parseable(df, report):
    if "Closing_Balance_ftm" not in df.columns:
        return
    original_nulls = df["Closing_Balance_ftm"].isna().sum()
    numeric = pd.to_numeric(df["Closing_Balance_ftm"], errors="coerce")
    unparsed = numeric.isna().sum() - original_nulls
    if unparsed > 0:
        report.log("WARN", "Closing_Balance_ftm parseable",
                    f"{unparsed:,} values could not be parsed as numeric")
    else:
        report.log("PASS", "Closing_Balance_ftm parseable", "all values numeric or null")


def check_fin_year_format(df, report):
    if "Fin_year" not in df.columns:
        return
    years = df["Fin_year"].dropna().unique()
    bad = [y for y in years if not (isinstance(y, str) and "-" in y and len(y) == 7)]
    if bad:
        report.log("WARN", "Fin_year format",
                    f"{len(bad)} unexpected formats (expected 'YYYY-YY'): {list(bad)[:5]}")
    else:
        report.log("PASS", "Fin_year format", f"all {len(years)} values match 'YYYY-YY'")


def check_month_range(df, report):
    if "Month_Number" not in df.columns:
        return
    months = pd.to_numeric(df["Month_Number"], errors="coerce").dropna()
    out_of_range = ((months < 1) | (months > 12)).sum()
    if out_of_range > 0:
        report.log("FAIL", "Month_Number range", f"{out_of_range:,} values outside 1-12")
    else:
        report.log("PASS", "Month_Number range", "all values in 1-12")


def check_segments_coverage(df, report):
    if "MIS_Location_Name" not in df.columns or "PnL_Group" not in df.columns:
        return
    if "Fin_year" not in df.columns:
        return
    counts = df.groupby(["MIS_Location_Name", "PnL_Group"])["Fin_year"].nunique()
    too_few = (counts < 2).sum()
    total_segs = len(counts)
    if too_few > 0:
        report.log("WARN", "Segments <2 years",
                    f"{too_few}/{total_segs} segments have fewer than 2 years of data")
    else:
        report.log("PASS", "Segments coverage", f"all {total_segs} segments have 2+ years")


def check_zero_balance_pnl_groups(df, report):
    if "PnL_Group" not in df.columns or "Closing_Balance_ftm" not in df.columns:
        return
    values = pd.to_numeric(df["Closing_Balance_ftm"], errors="coerce").fillna(0)
    group_sums = df.groupby("PnL_Group").apply(lambda g: (values[g.index] == 0).mean())
    all_zero = group_sums[group_sums >= 0.95]
    if len(all_zero) > 0:
        report.log("WARN", "All-zero PnL groups",
                    f"{len(all_zero)} groups have 95%+ zero values: {list(all_zero.index)}")
    else:
        report.log("PASS", "All-zero PnL groups", "no PnL groups are mostly zero")


# ── Main ───────────────────────────────────────────────────────


def run_quality_checks(df, label="", save_dir=None):
    print(f"\n{'=' * 60}")
    print(f"  CFO Data Quality Report{f' — {label}' if label else ''}")
    print(f"  {len(df):,} rows × {df.shape[1]} columns")
    print(f"  {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"{'=' * 60}\n")

    report = Report()

    # Shared checks
    check_required_columns(df, report, REQUIRED_COLUMNS)
    check_dtypes(df, report, EXPECTED_DTYPES)
    check_nulls(df, report, NULL_THRESHOLDS)
    check_duplicates(df, report, DUP_COLS)
    check_cardinality(df, report, CARDINALITY_CHECKS)

    # CFO-specific checks
    check_revenue_non_negative(df, report)
    check_closing_balance_parseable(df, report)
    check_fin_year_format(df, report)
    check_month_range(df, report)
    check_segments_coverage(df, report)
    check_zero_balance_pnl_groups(df, report)

    print(f"\n{'─' * 60}")
    print(f"  TOTAL: {report.passed} passed, {report.failed} failed, {report.warned} warnings")
    if report.failed == 0:
        print(f"  ✓ DATA QUALITY: PASSED")
    else:
        print(f"  ✗ DATA QUALITY: FAILED ({report.failed} issues)")
    print(f"{'─' * 60}")

    if save_dir:
        report.save(save_dir, prefix="cfo_dq")

    print()
    return report
