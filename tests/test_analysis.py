import numpy as np
import pandas as pd

from analysis.anomaly import detect
from analysis.causal.did import did_event_study, placebo, staggered_att
from analysis.rca.adtributor import adtributor, combo_search
from analysis.rca.ratio_decompose import decompose_ratio


def test_ratio_decomposition_identity_and_simpson():
    df = pd.DataFrame([
        {"segment": "low", "period": "base", "num": 40, "den": 100},
        {"segment": "high", "period": "base", "num": 60, "den": 100},
        {"segment": "low", "period": "cur", "num": 40, "den": 100},
        {"segment": "high", "period": "cur", "num": 120, "den": 200},
    ])
    out = decompose_ratio(df, "segment", "num", "den")
    assert np.isclose(out["total"].sum(), 160 / 300 - 0.5)
    assert np.isclose(out["rate"].sum(), 0)
    assert np.isclose(out["mix"].sum(), out["total"].sum())


def test_adtributor_finds_root_cause():
    df = pd.DataFrame({"region": ["CN"] * 50 + ["SEA"] * 50,
                       "base": [10] * 100, "cur": [10] * 50 + [100] * 50})
    causes = adtributor(df, ["region"])
    assert causes and causes[0].elements == ["SEA"]
    assert combo_search(df, ["region"])[0][0] == {"region": "SEA"}


def test_stl_detects_injected_spike():
    rows = [{"dt": f"2026-01-{i + 1:02d}", "v": 10 + np.sin(i)} for i in range(28)]
    rows[20]["v"] = 30
    result = detect(rows, "dt", "v")
    assert any(a["ts"].startswith("2026-01-21") for a in result["anomalies"])


def simulated_panel(seed=0, effect=2.0, violated=False):
    rng = np.random.default_rng(seed)
    rows = []
    for unit in range(80):
        g = 10 if unit < 40 else np.nan
        for t in range(30):
            rel = t - 10
            treat = 0 if np.isnan(g) or t < g else effect
            trend = (0.3 * rel if unit < 40 else 0) if violated else 0
            rows.append({"unit": unit, "time": pd.Timestamp("2026-01-01") + pd.Timedelta(days=t),
                         "y": 5 + unit * 0.01 + t * 0.05 + treat + trend + rng.normal(0, 0.2),
                         "g": pd.Timestamp("2026-01-11") if unit < 40 else pd.NaT})
    return pd.DataFrame(rows)


def test_did_event_study_and_placebo():
    panel = simulated_panel()
    result = did_event_study(panel, "unit", "time", "y", "g", leads=5, lags=8)
    assert result.att > 1.5
    assert result.pre_trend_pvalue > 0.01
    assert placebo(panel, "unit", "time", "y", "g", leads=5, lags=8).att < 0.5


def test_staggered_att_recovers_effect():
    out = staggered_att(simulated_panel(), "unit", "time", "y", "g")
    assert abs(out.attrs["att"] - 2.0) < 0.3


def test_parallel_trend_violation_is_rejected():
    result = did_event_study(simulated_panel(violated=True), "unit", "time", "y", "g", leads=5, lags=8)
    assert result.pre_trend_pvalue < 0.01
