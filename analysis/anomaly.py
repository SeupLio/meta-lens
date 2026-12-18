"""Explainable anomaly detection: STL decomposition + robust residual z-score."""
from __future__ import annotations

import numpy as np
import pandas as pd
from statsmodels.tsa.seasonal import STL


def detect(rows: list[dict], ts_col: str, value_col: str, period: int = 7,
           z_thresh: float = 3.5, known_events: list[str] | None = None) -> dict:
    s = pd.DataFrame(rows).copy()
    s[ts_col] = pd.to_datetime(s[ts_col])
    s = s.sort_values(ts_col).set_index(ts_col)[value_col].astype(float)
    if len(s) < 2 * period + 1:
        return {"anomalies": [], "method": "STL+robust_z", "note": f"series too short: {len(s)}"}
    res = STL(s, period=period, robust=True).fit()
    resid = res.resid
    med = float(np.median(resid))
    mad = float(np.median(np.abs(resid - med))) or 1e-9
    z = 0.6745 * (resid - med) / mad
    expected = res.trend + res.seasonal
    anomalies = []
    for t, zi in z.items():
        if abs(zi) >= z_thresh:
            ev = float(expected[t])
            anomalies.append({"ts": str(t), "value": float(s[t]), "expected": ev,
                              "deviation_pct": float((s[t] - ev) / ev) if ev else None,
                              "z": float(zi), "known_event": bool(known_events and str(t) in known_events)})
    return {"anomalies": anomalies, "method": "STL+robust_z", "z_thresh": z_thresh,
            "points": len(s), "period": period}
