"""Raha/Baran paired-dataset cell-level error detection evaluator."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from bench.common import RunCard


def _binary(series: pd.Series) -> np.ndarray:
    if series.dtype == bool:
        return series.to_numpy(dtype=bool)
    values = series.astype(str).str.strip().str.lower()
    mapping = {"1": True, "true": True, "error": True, "dirty": True, "yes": True,
               "0": False, "false": False, "clean": False, "no": False}
    unknown = set(values.unique()) - set(mapping)
    if unknown:
        raise ValueError(f"unrecognized binary labels: {sorted(unknown)[:5]}")
    return values.map(mapping).to_numpy(dtype=bool)


def evaluate(dirty: Path, clean: Path, predictions: Path, out_dir: Path | None = None) -> dict:
    card = RunCard("raha_baran", "T2", out_dir)
    for name, path in (("dirty", dirty), ("clean", clean), ("predictions", predictions)):
        card.dataset(name, path)
    d, c, p = pd.read_csv(dirty), pd.read_csv(clean), pd.read_csv(predictions)
    if not (d.shape == c.shape == p.shape):
        raise ValueError(f"shape mismatch: dirty={d.shape}, clean={c.shape}, predictions={p.shape}")
    if not (list(d.columns) == list(c.columns) == list(p.columns)):
        raise ValueError("column names/order must match")
    truth = (d.astype("string").fillna("__NULL__")
             .ne(c.astype("string").fillna("__NULL__")).to_numpy(dtype=bool).ravel())
    pred = np.column_stack([_binary(p[col]) for col in p.columns]).ravel()
    tp = int((truth & pred).sum())
    fp = int((~truth & pred).sum())
    fn = int((truth & ~pred).sum())
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    card.metric("cells", int(truth.size))
    card.metric("error_cells", int(truth.sum()))
    card.metric("cell_precision", precision)
    card.metric("cell_recall", recall)
    card.metric("cell_f1", f1)
    card.metric("confusion", {"tp": tp, "fp": fp, "fn": fn, "tn": int((~truth & ~pred).sum())})
    return card.finish()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--dirty", type=Path, required=True)
    ap.add_argument("--clean", type=Path, required=True)
    ap.add_argument("--predictions", type=Path, required=True)
    ap.add_argument("--out", type=Path)
    args = ap.parse_args()
    print(json.dumps(evaluate(args.dirty, args.clean, args.predictions, args.out), ensure_ascii=False, indent=2))
