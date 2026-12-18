"""Adtributor-style multidimensional RCA with JS surprise and explanatory power."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd


@dataclass
class RootCause:
    dimension: str
    elements: list[str]
    explanatory_power: float
    surprise: float


def _js_term(p: float, q: float) -> float:
    p, q = max(float(p), 1e-12), max(float(q), 1e-12)
    m = (p + q) / 2
    return 0.5 * (p * np.log(p / m) + q * np.log(q / m))


def adtributor(df: pd.DataFrame, dims: list[str], base_col: str = "base", cur_col: str = "cur",
               teep: float = 0.1, tep: float = 0.67, k: int = 3,
               min_surprise: float = 1e-4) -> list[RootCause]:
    tb, tc = float(df[base_col].sum()), float(df[cur_col].sum())
    delta = tc - tb
    if abs(delta) < 1e-9:
        return []
    candidates = []
    for d in dims:
        g = df.groupby(d)[[base_col, cur_col]].sum()
        ep = (g[cur_col] - g[base_col]) / delta
        p = g[base_col] / tb if tb else g[base_col] * 0
        q = g[cur_col] / tc if tc else g[cur_col] * 0
        surprise = pd.Series({e: _js_term(p[e], q[e]) for e in g.index})
        chosen, cum_ep, cum_s = [], 0.0, 0.0
        for e in surprise.sort_values(ascending=False).index:
            if ep[e] < teep:
                continue
            chosen.append(str(e)); cum_ep += float(ep[e]); cum_s += float(surprise[e])
            if cum_ep >= tep:
                break
        if cum_ep >= tep and cum_s >= min_surprise:
            candidates.append(RootCause(d, chosen, cum_ep, cum_s))
    return sorted(candidates, key=lambda c: c.surprise, reverse=True)[:k]


def combo_search(df: pd.DataFrame, dims: list[str], base_col: str = "base", cur_col: str = "cur",
                 max_order: int = 2, top: int = 5) -> list[tuple[dict, float]]:
    """Enumerate dimension combinations and rank by absolute explained change."""
    tb, tc = float(df[base_col].sum()), float(df[cur_col].sum())
    total_delta = tc - tb
    if abs(total_delta) < 1e-12:
        return []
    candidates = []
    for order in range(1, min(max_order, len(dims)) + 1):
        from itertools import combinations, product
        for ds in combinations(dims, order):
            g = df.groupby(list(ds))[[base_col, cur_col]].sum()
            for key, row in g.iterrows():
                key = key if isinstance(key, tuple) else (key,)
                cause = dict(zip(ds, map(str, key)))
                change = float(row[cur_col] - row[base_col])
                candidates.append((cause, abs(change) / abs(total_delta)))
    # Keep the most specific explanation for identical key sets, then rank.
    return sorted(candidates, key=lambda x: x[1], reverse=True)[:top]
