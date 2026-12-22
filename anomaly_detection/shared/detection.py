"""
Shared anomaly detection engine — robust two-pass decomposition + MAD thresholding.
Used by both transactional and CFO pipelines.
"""

import numpy as np


def decompose_once(values, period_arr, trend_window=7):
    n = len(values)
    vals = values.copy()
    hw = trend_window // 2

    trend = np.full(n, np.nan)
    for i in range(hw, n - hw):
        trend[i] = np.nanmean(vals[i - hw:i + hw + 1])

    first_valid = next((i for i in range(n) if not np.isnan(trend[i])), hw)
    last_valid = next((i for i in range(n - 1, -1, -1) if not np.isnan(trend[i])), n - hw - 1)
    trend[:first_valid] = trend[first_valid]
    trend[last_valid + 1:] = trend[last_valid]

    detrended = vals - trend

    unique_periods = sorted(set(period_arr))
    seasonal_map = {}
    for p in unique_periods:
        mask = period_arr == p
        if mask.sum() > 0:
            seasonal_map[p] = np.nanmedian(detrended[mask])
        else:
            seasonal_map[p] = 0.0

    mean_seasonal = np.mean(list(seasonal_map.values()))
    for p in seasonal_map:
        seasonal_map[p] -= mean_seasonal

    seasonal = np.array([seasonal_map.get(p, 0) for p in period_arr])
    residual = vals - trend - seasonal
    return trend, seasonal, residual, seasonal_map


def decompose_robust(values, period_arr, trend_window=7):
    trend1, seasonal1, resid1, _ = decompose_once(values, period_arr, trend_window)

    med1 = np.nanmedian(resid1)
    mad1 = np.nanmedian(np.abs(resid1 - med1))
    smad1 = max(mad1 * 1.4826, 1e-9)

    cleaned = values.copy()
    extreme = np.abs(resid1 - med1) > 4 * smad1
    cleaned[extreme] = trend1[extreme] + seasonal1[extreme]

    trend2, seasonal2, _, seasonal_map2 = decompose_once(cleaned, period_arr, trend_window)
    residual = values - trend2 - seasonal2
    return trend2, seasonal2, residual, seasonal_map2


def compute_score(residual_val, k, smad):
    breach_ratio = abs(residual_val) / (k * smad)
    if breach_ratio <= 0:
        return 0.0
    raw = 50 + 50 * np.log2(breach_ratio) / 3
    return round(min(100, max(0, raw)), 1)


def get_trend_direction(trend, idx):
    if idx >= 2:
        recent = trend[idx] - trend[idx - 2]
    elif idx >= 1:
        recent = trend[idx] - trend[idx - 1]
    else:
        return "flat"
    pct = (recent / abs(trend[idx - 1]) * 100) if trend[idx - 1] != 0 else 0
    if pct > 5:
        return "rising"
    elif pct < -5:
        return "declining"
    return "flat"


def detect_anomalies(values, period_arr, k, eval_window, min_periods, trend_window,
                     severity_thresholds=None, severity_is_lakhs=False):
    """
    Core anomaly detection on a single time series.

    Parameters:
        values: array of observed values
        period_arr: array of period identifiers (month number, day-of-week, etc.)
        k: MAD multiplier threshold
        eval_window: how many recent points to evaluate
        min_periods: minimum data points required
        trend_window: window size for trend estimation (must be odd)
        severity_thresholds: dict with keys 'critical', 'high', 'medium' — absolute thresholds
        severity_is_lakhs: if True, deviation is converted to lakhs before severity check

    Returns:
        dict with 'skipped', 'n', 'anomalies', and optionally decomposition arrays
    """
    vals = values.astype(float)
    n = len(vals)

    valid = ~np.isnan(vals)
    if valid.sum() < min_periods:
        return {"skipped": True, "n": int(valid.sum()), "anomalies": []}

    vals_filled = np.where(np.isnan(vals), 0.0, vals)

    tw = min(trend_window, max(3, n // 3))
    if tw % 2 == 0:
        tw = max(3, tw - 1)

    trend, seasonal, residual, _ = decompose_robust(vals_filled, period_arr, tw)

    finite_resid = residual[~np.isnan(residual)]
    if len(finite_resid) == 0:
        return {"skipped": True, "n": n, "anomalies": []}

    med = np.median(finite_resid)
    mad = np.median(np.abs(finite_resid - med))
    smad = max(mad * 1.4826, 1e-9)
    lo = med - k * smad
    hi = med + k * smad

    sev_t = severity_thresholds or {"critical": 30, "high": 15, "medium": 7}

    start = max(0, n - eval_window)
    anomalies = []
    for i in range(start, n):
        r = residual[i]
        if np.isnan(r):
            continue
        if lo <= r <= hi:
            continue

        expected = trend[i] + seasonal[i]
        observed = vals_filled[i]
        dev = observed - expected
        dev_abs = abs(dev)
        dev_check = dev_abs / 1e5 if severity_is_lakhs else dev_abs
        dev_pct = (dev / expected * 100) if expected != 0 else np.nan

        if dev_check >= sev_t["critical"]:
            sev = "CRITICAL"
        elif dev_check >= sev_t["high"]:
            sev = "HIGH"
        elif dev_check >= sev_t["medium"]:
            sev = "MEDIUM"
        else:
            sev = "LOW"

        score = compute_score(r, k, smad)

        anomalies.append({
            "idx": i,
            "observed_value": round(observed, 2),
            "expected_value": round(expected, 2),
            "trend_value": round(trend[i], 2),
            "seasonal_value": round(seasonal[i], 2),
            "trend_direction": get_trend_direction(trend, i),
            "deviation_abs": round(dev_abs, 2),
            "deviation_pct": round(dev_pct, 1) if not np.isnan(dev_pct) else None,
            "deviation_score": score,
            "direction": "above" if r > 0 else "below",
            "severity": sev,
            "residual": round(r, 2),
            "lower_bound": round(expected + lo, 2),
            "upper_bound": round(expected + hi, 2),
            "series_mad": round(mad, 2),
            "series_smad": round(smad, 2),
            "series_length": n,
        })

    return {
        "skipped": False,
        "n": n,
        "anomalies": anomalies,
        "trend": trend,
        "seasonal": seasonal,
        "residual": residual,
        "med": med, "mad": mad, "smad": smad,
        "lo": lo, "hi": hi,
    }
