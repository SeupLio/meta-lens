"""TSB-AD univariate adapter: STL + robust z, point F1 and range-based PR.

The official TSB-AD files are header CSV files with ``Data,Label`` columns.
``timestamp,value[,Label]`` and separate label CSVs are also accepted. No
unlabelled series is scored: the adapter fails closed instead of inventing
anomaly ranges.

VUS-PR follows Paparrizos et al. (VLDB 2022): for each buffer size the truth
ranges are extended with the official square-root existence weight, recall is the overlap
reward multiplied by the existence reward, and PR AUC is averaged over buffer
sizes. The 250-threshold trapezoidal integration and P_new normalization match
TheDatumOrg/VUS ``RangeAUC_volume_opt``. ``max_window`` is the maximum buffer
size (not the one-sided extension); by default it is min(200, len // 10).
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import numpy as np
import pandas as pd
from statsmodels.tsa.seasonal import STL

from analysis.anomaly import detect
from bench.common import RunCard

_TIME_NAMES = {"timestamp", "time", "datetime", "date", "ts"}
_VALUE_NAMES = {"value", "data"}


def _binary(values, name: str = "labels") -> np.ndarray:
    arr = np.asarray(values)
    if arr.ndim != 1 or arr.size == 0:
        raise ValueError(f"{name} must be a non-empty one-dimensional array")
    if arr.dtype == bool:
        return arr.astype(int)
    try:
        numeric = arr.astype(float)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must contain only binary values") from exc
    if not np.isfinite(numeric).all() or not np.isin(numeric, [0, 1]).all():
        raise ValueError(f"{name} must contain only 0/1 values")
    return numeric.astype(int)


def point_metrics(labels, predictions) -> dict[str, float | int]:
    truth, pred = _binary(labels), _binary(predictions, "predictions")
    if truth.shape != pred.shape:
        raise ValueError("labels and predictions must have the same length")
    tp = int(np.sum((truth == 1) & (pred == 1)))
    fp = int(np.sum((truth == 0) & (pred == 1)))
    fn = int(np.sum((truth == 1) & (pred == 0)))
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    return {"tp": tp, "fp": fp, "fn": fn,
            "precision": precision, "recall": recall,
            "f1": 2 * precision * recall / (precision + recall) if precision + recall else 0.0}


def _ranges(labels: np.ndarray) -> list[tuple[int, int]]:
    padded = np.concatenate(([0], labels, [0]))
    changes = np.diff(padded)
    return list(zip(np.flatnonzero(changes == 1).tolist(), (np.flatnonzero(changes == -1) - 1).tolist()))


def _merge_ranges(ranges: list[tuple[int, int]]) -> list[tuple[int, int]]:
    merged: list[tuple[int, int]] = []
    for start, end in ranges:
        if merged and start <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return merged


def _range_pr_at_window(labels: np.ndarray, scores: np.ndarray, window: int,
                        thresholds: np.ndarray) -> float:
    """Official VUS range PR AUC for one buffer size, including endpoints."""
    n = len(labels)
    original = _ranges(labels)
    radius = window // 2
    segments = _merge_ranges([(max(0, s - radius), min(n - 1, e + radius)) for s, e in original])
    if window:
        distances = np.arange(1, radius + 1)
        weights = np.sqrt(1 - distances / window)
        extended = np.zeros(n)
        for start, end in original:
            right = end + distances
            left = start - distances
            right_valid = right < n
            left_valid = left >= 0
            extended[right[right_valid]] += weights[right_valid]
            extended[left[left_valid]] += weights[left_valid]
        extended = np.minimum(1.0, labels + extended)
    else:
        extended = labels.astype(float)

    # Only points in a maximal extended region can affect TP or existence.
    region = np.concatenate([np.arange(s, e + 1) for s, e in segments])
    order = region[np.argsort(-scores[region], kind="stable")]
    count = np.searchsorted(-scores[order], -thresholds, side="right")
    cumulative = np.concatenate(([0], np.cumsum(labels[order] > 0)))
    tp = cumulative[count]
    p_original = float(labels.sum())
    p_new = (p_original + (cumulative[-1] + tp - cumulative[count])) / 2
    n_pred = np.array([np.sum(scores >= threshold) for threshold in thresholds], dtype=float)
    existence = np.sum([scores[s:e + 1].max() >= thresholds for s, e in segments], axis=0)
    range_recall = np.minimum(tp / p_new, 1.0) * (existence / len(segments))
    precision = np.divide(tp, n_pred, out=np.ones_like(tp, dtype=float), where=n_pred > 0)

    # VUS uses right-endpoint precision, starting from (recall=0, precision=1).
    width = np.diff(np.concatenate(([0.0], range_recall)))
    return float(np.sum(width * precision))


def range_auc_pr(labels, scores, max_window: int = 0, num_thresholds: int = 250) -> float:
    """Range-based PR AUC at ``max_window`` (zero means no range extension)."""
    truth = _binary(labels)
    score = np.asarray(scores, dtype=float)
    if score.ndim != 1 or score.shape != truth.shape:
        raise ValueError("scores and labels must be non-empty one-dimensional arrays of equal length")
    if not np.isfinite(score).all():
        raise ValueError("scores must be finite")
    if not truth.any():
        raise ValueError("VUS-PR is undefined without at least one labelled anomaly")
    if not isinstance(max_window, (int, np.integer)) or max_window < 0:
        raise ValueError("max_window must be a non-negative integer")
    if num_thresholds < 2:
        raise ValueError("num_thresholds must be at least 2")
    thresholds = np.sort(score)[::-1][np.linspace(0, len(score) - 1, num_thresholds).astype(int)]
    return _range_pr_at_window(truth, score, int(max_window), thresholds)


def vus_pr(labels, scores, max_window: int | None = None, num_thresholds: int = 250) -> float:
    """Mean range PR AUC over buffer sizes 0..max_window (Paparrizos VUS-PR)."""
    truth = _binary(labels)
    score = np.asarray(scores, dtype=float)
    if score.ndim != 1 or score.shape != truth.shape or not len(score):
        raise ValueError("scores and labels must be non-empty one-dimensional arrays of equal length")
    if not np.isfinite(score).all():
        raise ValueError("scores must be finite")
    if not truth.any():
        raise ValueError("VUS-PR is undefined without at least one labelled anomaly")
    if max_window is None:
        max_window = min(200, len(score) // 10)
    if not isinstance(max_window, (int, np.integer)) or max_window < 0:
        raise ValueError("max_window must be a non-negative integer")
    if num_thresholds < 2:
        raise ValueError("num_thresholds must be at least 2")
    thresholds = np.sort(score)[::-1][np.linspace(0, len(score) - 1, num_thresholds).astype(int)]
    values = [_range_pr_at_window(truth, score, window, thresholds) for window in range(int(max_window) + 1)]
    return float(np.mean(values))


def _read_csv(path: Path) -> pd.DataFrame:
    if not path.is_file():
        raise ValueError(f"CSV does not exist: {path}")
    raw = pd.read_csv(path, header=None, nrows=1)
    first = [str(v).strip() for v in raw.iloc[0].tolist()]
    has_header = any(v.lower() in _TIME_NAMES | _VALUE_NAMES | {"label"} for v in first)
    return pd.read_csv(path, header=0 if has_header else None)


def _time_column(df: pd.DataFrame) -> str | None:
    return next((c for c in df.columns if str(c).strip().lower() in _TIME_NAMES), None)


def load_series(data: str | Path, labels: str | Path | None = None) -> tuple[pd.DataFrame, np.ndarray, str]:
    """Read official or timestamped data, returning time-indexed values and truth."""
    path = Path(data)
    df = _read_csv(path)
    if df.empty:
        raise ValueError("data CSV is empty")
    df.columns = [str(c).strip() for c in df.columns]
    lowered = {c.lower(): c for c in df.columns}
    label_col = lowered.get("label")
    time_col = _time_column(df)
    value_col = lowered.get("value") or lowered.get("data")
    if value_col is None:
        # Headerless TSB-style input is interpreted as timestamp,value.
        if len(df.columns) == 2:
            df.columns = ["timestamp", "value"]
            time_col, value_col = "timestamp", "value"
        else:
            raise ValueError("data CSV requires a value/Data column")
    if time_col is None:
        df.insert(0, "timestamp", np.arange(len(df)))
        time_col = "timestamp"
    times = pd.to_datetime(df[time_col], errors="raise")
    values = pd.to_numeric(df[value_col], errors="raise").to_numpy(dtype=float)
    if times.isna().any() or times.duplicated().any():
        raise ValueError("timestamps must be valid and unique")
    if not np.isfinite(values).all():
        raise ValueError("data values must be finite")
    out = pd.DataFrame({"timestamp": times, "value": values}).sort_values("timestamp").reset_index(drop=True)

    if labels is not None:
        label_frame = _read_csv(Path(labels))
        if label_frame.empty:
            raise ValueError("labels CSV is empty")
        label_frame.columns = [str(c).strip() for c in label_frame.columns]
        label_lower = {c.lower(): c for c in label_frame.columns}
        truth_col = label_lower.get("label") or label_lower.get("labels") or label_lower.get("y")
        if truth_col is None:
            if label_frame.shape[1] == 1:
                truth_col = label_frame.columns[0]
            else:
                raise ValueError("labels CSV requires a Label column")
        label_time = _time_column(label_frame)
        if label_time is not None:
            lt = pd.to_datetime(label_frame[label_time], errors="raise")
            if lt.isna().any() or lt.duplicated().any():
                raise ValueError("label timestamps must be valid and unique")
            if len(lt) != len(out) or set(lt) != set(out["timestamp"]):
                raise ValueError("label timestamps must exactly match data timestamps")
            aligned = pd.Series(label_frame[truth_col].to_numpy(), index=lt).reindex(out["timestamp"])
        else:
            if len(label_frame) != len(out):
                raise ValueError("positional labels must have exactly one row per data point")
            aligned = label_frame[truth_col]
        truth = _binary(aligned.to_numpy())
        label_source = str(Path(labels))
    elif label_col is not None:
        truth = _binary(df.loc[out.index, label_col].to_numpy())
        label_source = str(path)
    else:
        raise ValueError("missing anomaly labels: provide a Label column or --labels; refusing to fabricate ground truth")
    if not truth.any():
        raise ValueError("labels contain no anomaly (no positive range); VUS-PR is undefined")
    return out, truth, label_source


def _robust_z_scores(series: pd.DataFrame, period: int) -> np.ndarray:
    """Continuous |robust z| scores using the same formula as analysis.anomaly.detect."""
    s = series.set_index("timestamp")["value"].astype(float)
    if len(s) < 2 * period + 1:
        return np.zeros(len(s), dtype=float)
    resid = STL(s, period=period, robust=True).fit().resid
    med = float(np.median(resid))
    mad = float(np.median(np.abs(resid - med))) or 1e-9
    return np.abs(0.6745 * (resid.to_numpy() - med) / mad)


def evaluate(data: str | Path, labels: str | Path | None = None, period: int = 7,
             z_thresh: float = 3.5, max_window: int | None = None,
             out_dir: str | Path | None = None) -> dict:
    if period < 2:
        raise ValueError("period must be at least 2")
    if not np.isfinite(z_thresh) or z_thresh <= 0:
        raise ValueError("z_thresh must be positive and finite")
    card = RunCard("tsb_ad", "T2", out_dir)
    card.dataset("data", data)
    if labels is not None:
        card.dataset("labels", labels)
    try:
        frame, truth, label_source = load_series(data, labels)
        rows = frame.rename(columns={"timestamp": "ts", "value": "value"}).to_dict("records")
        started = time.perf_counter()
        detection = detect(rows, "ts", "value", period=period, z_thresh=z_thresh)
        scores = _robust_z_scores(frame, period)
        runtime_ms = (time.perf_counter() - started) * 1000
        # detect() owns the point decisions; continuous scores are only for range PR.
        anomaly_times = {pd.Timestamp(item["ts"]) for item in detection["anomalies"]}
        predictions = frame["timestamp"].isin(anomaly_times).to_numpy(dtype=int)
        point = point_metrics(truth, predictions)
        card.metric("points", len(frame))
        card.metric("anomaly_points", int(truth.sum()))
        card.metric("point_precision", point["precision"])
        card.metric("point_recall", point["recall"])
        card.metric("point_f1", point["f1"])
        card.metric("confusion", {"tp": point["tp"], "fp": point["fp"], "fn": point["fn"],
                                  "tn": int(len(frame) - point["tp"] - point["fp"] - point["fn"])})
        card.metric("runtime_ms", runtime_ms, scope="detect and continuous scoring; excludes CSV/metrics")
        window = min(200, len(frame) // 10) if max_window is None else max_window
        card.metric("range_auc_pr", range_auc_pr(truth, scores, max_window=window))
        card.metric("vus_pr", vus_pr(truth, scores, max_window=window))
        card.metric("max_window", int(window))
        card.metric("period", period)
        card.metric("z_thresh", z_thresh)
        card.metric("label_source", label_source)
        card.note("TSB-AD adapter execution on local data; not a leaderboard submission or official benchmark run.")
        card.note("VUS-PR uses 250 thresholds and buffer sizes 0..max_window; default max_window=min(200, n//10).")
        card.note("STL+robust z is fitted twice (detect plus continuous scores); runtime includes both fits.")
        return card.finish()
    except Exception as exc:
        card.finish(status="failed", error=str(exc))
        raise


def main(argv: list[str] | None = None) -> dict:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True, help="TSB-AD CSV (Data,Label or timestamp,value[,Label])")
    parser.add_argument("--labels", type=Path, help="separate label CSV (Label or timestamp,Label)")
    parser.add_argument("--period", type=int, default=7)
    parser.add_argument("--z-thresh", type=float, default=3.5)
    parser.add_argument("--max-window", type=int, help="maximum VUS buffer size; default min(200, n//10)")
    parser.add_argument("--out", type=Path, help="RunCard output directory")
    args = parser.parse_args(argv)
    return evaluate(args.data, args.labels, args.period, args.z_thresh, args.max_window, args.out)


if __name__ == "__main__":
    print(json.dumps(main(), ensure_ascii=False, indent=2))
