"""DID, dynamic event study, placebo tests and not-yet-treated staggered ATT.

The staggered estimator follows Callaway–Sant'Anna: each cohort/time ATT uses
never-treated units as controls and compares changes from g-1 to t. Cohort
weights are proportional to group size. A unit-cluster bootstrap provides CI.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd
import statsmodels.formula.api as smf


@dataclass
class EventStudyResult:
    coefs: pd.DataFrame
    pre_trend_pvalue: float
    att: float
    att_ci: tuple[float, float]


def did_event_study(panel: pd.DataFrame, unit: str, time: str, y: str, treat_time_col: str,
                    leads: int = 7, lags: int = 14, cluster: str | None = None) -> EventStudyResult:
    df = panel.copy()
    df[time] = pd.to_datetime(df[time]) if np.issubdtype(df[time].dtype, np.datetime64) else df[time]
    treatment = pd.to_datetime(df[treat_time_col]) if np.issubdtype(df[treat_time_col].dtype, np.datetime64) else df[treat_time_col]
    rel = df[time] - treatment
    if np.issubdtype(rel.dtype, np.timedelta64):
        rel = rel.dt.days
    df["_rel"] = rel.clip(lower=-leads, upper=lags)
    terms = []
    for k in range(-leads, lags + 1):
        if k == -1:
            continue
        name = f"rel_m{abs(k)}" if k < 0 else f"rel_p{k}"
        df[name] = ((df["_rel"] == k) & df[treat_time_col].notna()).astype(int)
        # 没有处理组变异的相对期会与单位/时间固定效应共线，必须剔除。
        if df[name].nunique() > 1:
            terms.append((k, name))
    if not terms:
        raise ValueError("no estimable event-time terms")
    formula = f"{y} ~ " + " + ".join(n for _, n in terms) + f" + C({unit}) + C({time})"
    fit = smf.ols(formula, data=df).fit(cov_type="cluster", cov_kwds={"groups": df[cluster or unit]})
    rows = [{"rel_time": k, "coef": float(fit.params[n]), "se": float(fit.bse[n]),
             "ci_low": float(fit.params[n] - 1.96 * fit.bse[n]),
             "ci_high": float(fit.params[n] + 1.96 * fit.bse[n])} for k, n in terms]
    pre = [n for k, n in terms if k < -1]
    try:
        pre_p = float(fit.f_test(" = 0, ".join(pre) + " = 0").pvalue) if pre else float("nan")
    except (ValueError, np.linalg.LinAlgError):
        # 秩亏（例如聚类数过少）时无法做联合 F 检验，不阻断主估计。
        pre_p = float("nan")
    post = [n for k, n in terms if k >= 0]
    if not post:
        return EventStudyResult(pd.DataFrame(rows), pre_p, float("nan"), (float("nan"), float("nan")))
    w = np.ones(len(post)) / len(post)
    att = float(w @ fit.params[post].values)
    se = float(np.sqrt(w @ fit.cov_params().loc[post, post].values @ w))
    return EventStudyResult(pd.DataFrame(rows).sort_values("rel_time"), pre_p, att, (att - 1.96 * se, att + 1.96 * se))


def placebo(panel: pd.DataFrame, unit: str, time: str, y: str, treat_time_col: str,
            shift_days: int = -21, **kw) -> EventStudyResult:
    df = panel.copy()
    df["_fake"] = df[treat_time_col] + pd.Timedelta(days=shift_days)
    df = df[(df[treat_time_col].isna()) | (df[time] < df[treat_time_col])]
    # 若提前后的日期早于观测起点，把安慰剂处理放到真实处理前观测窗的中点，
    # 保证既有前期又有后期，避免所有相对期落到同一端导致共线。
    observed_start = df[time].min()
    early = df["_fake"] < observed_start
    if early.any():
        pre_end = df.loc[df[treat_time_col].notna(), time].max()
        fake = observed_start + (pre_end - observed_start) / 2
        df.loc[early, "_fake"] = fake
    return did_event_study(df, unit, time, y, "_fake", **kw)


def staggered_att(panel: pd.DataFrame, unit: str, time: str, y: str, treat_time_col: str,
                  n_boot: int = 0, seed: int = 42) -> pd.DataFrame:
    """Return group-time ATT(g,t), plus weighted aggregate ATT and bootstrap CI."""
    df = panel.copy()
    cohorts = sorted(df.loc[df[treat_time_col].notna(), treat_time_col].unique())
    never = df[treat_time_col].isna()
    if not cohorts:
        raise ValueError("no treated cohorts")
    rows = []
    for g in cohorts:
        base_t = g - pd.Timedelta(days=1) if isinstance(g, pd.Timestamp) else g - 1
        treated = df[treat_time_col] == g
        for t in sorted(df.loc[df[time] >= g, time].unique()):
            def change(mask):
                a = df.loc[mask & (df[time] == base_t), y]
                b = df.loc[mask & (df[time] == t), y]
                if a.empty or b.empty:
                    return np.nan
                return float(b.mean() - a.mean())
            att = change(treated) - change(never)
            rows.append({"cohort": g, "time": t, "att": att, "group_size": int(treated.sum())})
    out = pd.DataFrame(rows).dropna()
    if out.empty:
        raise ValueError("no estimable group-time effects")
    weights = out["group_size"] / out["group_size"].sum()
    estimate = float((out["att"] * weights).sum())
    out.attrs["att"] = estimate
    out.attrs["ci"] = (float("nan"), float("nan"))
    if n_boot:
        rng = np.random.default_rng(seed)
        units = df[unit].unique()
        boots = []
        for _ in range(n_boot):
            sampled = rng.choice(units, size=len(units), replace=True)
            b = pd.concat([df[df[unit] == u] for u in sampled], ignore_index=True)
            try:
                boots.append(staggered_att(b, unit, time, y, treat_time_col).attrs["att"])
            except ValueError:
                continue
        if boots:
            out.attrs["ci"] = tuple(float(x) for x in np.quantile(boots, [0.025, 0.975]))
    return out
