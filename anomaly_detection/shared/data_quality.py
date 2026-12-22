"""
Shared data quality report framework.
Each pipeline defines its own checks; this provides the Report class and common utilities.
"""

import os
import json
from datetime import datetime

import pandas as pd
import numpy as np


class Report:
    def __init__(self):
        self.checks = []
        self.passed = 0
        self.failed = 0
        self.warned = 0

    def log(self, status, check_name, detail=""):
        icon = {"PASS": "✓", "FAIL": "✗", "WARN": "⚠"}[status]
        self.checks.append((status, check_name, detail))
        if status == "PASS":
            self.passed += 1
        elif status == "FAIL":
            self.failed += 1
        else:
            self.warned += 1
        print(f"  {icon} {check_name}: {detail}" if detail else f"  {icon} {check_name}")

    def to_records(self):
        return [{"status": s, "check": c, "detail": d} for s, c, d in self.checks]

    def save(self, output_dir=None, prefix="dq_report"):
        # File saving removed — results go to the database only.
        return None, None


# ── Common check functions ──────────────────────────────────


def check_required_columns(df, report, required_columns):
    missing = [c for c in required_columns if c not in df.columns]
    if missing:
        report.log("FAIL", "Required columns", f"missing: {missing}")
    else:
        report.log("PASS", "Required columns", f"all {len(required_columns)} present")


def check_dtypes(df, report, expected_dtypes):
    for col, expected in expected_dtypes.items():
        if col not in df.columns:
            continue
        dtype = df[col].dtype
        if expected == "numeric":
            ok = pd.api.types.is_numeric_dtype(dtype)
        elif expected == "numeric_or_decimal":
            ok = pd.api.types.is_numeric_dtype(dtype) or dtype == object
        elif expected == "string":
            ok = dtype == object or pd.api.types.is_string_dtype(dtype)
        elif expected == "string_or_datetime":
            ok = (dtype == object or pd.api.types.is_string_dtype(dtype)
                  or pd.api.types.is_datetime64_any_dtype(dtype))
        elif expected == "datetime":
            ok = pd.api.types.is_datetime64_any_dtype(dtype)
        else:
            ok = True
        if ok:
            report.log("PASS", f"Dtype {col}", f"{dtype}")
        else:
            report.log("FAIL", f"Dtype {col}", f"expected {expected}, got {dtype}")


def check_nulls(df, report, null_thresholds):
    total = len(df)
    for col, max_pct in null_thresholds.items():
        if col not in df.columns:
            continue
        null_count = df[col].isna().sum()
        null_pct = null_count / total if total > 0 else 0
        if null_pct > max_pct:
            report.log("FAIL", f"Nulls {col}",
                        f"{null_count:,} nulls ({null_pct:.1%}), threshold {max_pct:.0%}")
        elif null_pct > 0:
            report.log("PASS", f"Nulls {col}",
                        f"{null_count:,} nulls ({null_pct:.1%}), within {max_pct:.0%}")
        else:
            report.log("PASS", f"Nulls {col}", "0 nulls")


def check_cardinality(df, report, cardinality_checks):
    for col, (lo, hi) in cardinality_checks.items():
        if col not in df.columns:
            continue
        n = df[col].nunique()
        if n < lo or n > hi:
            report.log("WARN", f"Cardinality {col}", f"{n} unique (expected {lo}-{hi})")
        else:
            report.log("PASS", f"Cardinality {col}", f"{n} unique values")


def check_duplicates(df, report, dup_cols):
    present = [c for c in dup_cols if c in df.columns]
    if len(present) < 2:
        return
    dups = df.duplicated(subset=present, keep=False).sum()
    if dups > 0:
        pct = dups / len(df)
        status = "FAIL" if pct > 0.10 else "WARN"
        report.log(status, "Duplicate rows",
                    f"{dups:,} duplicates on {present} ({pct:.1%})")
    else:
        report.log("PASS", "Duplicate rows", "no duplicates")
