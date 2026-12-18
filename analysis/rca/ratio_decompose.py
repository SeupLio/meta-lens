"""Exact mix/rate decomposition: ΔR = ΣΔw·r0 + Σw0·Δr + ΣΔw·Δr."""
from __future__ import annotations

import pandas as pd


def decompose_ratio(df: pd.DataFrame, segment: str, num: str, den: str,
                    period_col: str = "period", base: str = "base", cur: str = "cur") -> pd.DataFrame:
    p = df.pivot_table(index=segment, columns=period_col, values=[num, den], aggfunc="sum", fill_value=0)
    n0, n1, d0, d1 = p[(num, base)], p[(num, cur)], p[(den, base)], p[(den, cur)]
    if d0.sum() <= 0 or d1.sum() <= 0:
        raise ValueError("both periods require a positive denominator")
    w0, w1 = d0 / d0.sum(), d1 / d1.sum()
    r0, r1 = (n0 / d0.where(d0 != 0)).fillna(0.0), (n1 / d1.where(d1 != 0)).fillna(0.0)
    out = pd.DataFrame({"w_base": w0, "w_cur": w1, "r_base": r0, "r_cur": r1,
                        "mix": (w1 - w0) * r0, "rate": w0 * (r1 - r0),
                        "interaction": (w1 - w0) * (r1 - r0)})
    out["total"] = out["mix"] + out["rate"] + out["interaction"]
    delta = float(n1.sum() / d1.sum() - n0.sum() / d0.sum())
    assert abs(float(out["total"].sum()) - delta) < 1e-9, "decomposition identity violated"
    return out.sort_values("total", key=lambda s: s.abs(), ascending=False)
