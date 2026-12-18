"""Execution-feedback reward for NL→MetricQL with diagnosable error types."""
from __future__ import annotations

import json
from dataclasses import dataclass


@dataclass
class RewardOut:
    reward: float
    error_type: str | None


def _norm(row: dict) -> tuple:
    return tuple(sorted((k, round(v, 6) if isinstance(v, float) else v) for k, v in row.items()))


def _rows_equal(a: list[dict], b: list[dict], ordered: bool, tol: float = 1e-6) -> bool:
    if len(a) != len(b):
        return False
    if ordered:
        return all(_norm(x) == _norm(y) for x, y in zip(a, b))
    return sorted(map(_norm, a)) == sorted(map(_norm, b))


def reward(pred_text: str, gold: dict, gold_rows: list[dict], semantic, partial: bool = True) -> RewardOut:
    from semantic.schema import MetricQuery
    try:
        pred = MetricQuery.model_validate(json.loads(pred_text))
        sql = semantic.compile(pred)
    except Exception:
        return RewardOut(0.0, "compile_error")
    value = 0.1
    try:
        rows = semantic.execute_sync(sql, limit=1000)
    except Exception:
        return RewardOut(value, "exec_error")
    if _rows_equal(rows, gold_rows, ordered=bool(gold.get("order_by"))):
        return RewardOut(1.1, None)
    if set(pred.metrics) != set(gold["metrics"]):
        error = "metric_wrong"
    elif set(pred.group_by) != set(gold.get("group_by", [])):
        error = "dim_wrong"
    elif (pred.time.model_dump() if pred.time else None) != gold.get("time"):
        error = "time_wrong"
    else:
        error = "filter_wrong"
    if partial:
        value += 0.2 * (set(pred.metrics) == set(gold["metrics"]))
        value += 0.1 * (set(pred.group_by) == set(gold.get("group_by", [])))
        value += 0.1 * ((pred.time.model_dump() if pred.time else None) == gold.get("time"))
    return RewardOut(value, error)
