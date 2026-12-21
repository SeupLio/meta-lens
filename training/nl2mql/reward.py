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


def _ordered_ok(rows: list[dict], order_by: list[dict], tol: float = 1e-6) -> bool:
    """Rows must be non-increasing/non-decreasing on every order_by key; ties may appear in any order."""
    for ob in order_by or []:
        key = ob.get("metric") or ob.get("dim")
        if not key:
            continue
        desc = bool(ob.get("desc"))
        values = [row.get(key) for row in rows]
        if any(v is None for v in values):
            return False
        for x, y in zip(values, values[1:]):
            try:
                if desc and x < y - tol:
                    return False
                if not desc and x > y + tol:
                    return False
            except TypeError:
                return False
    return True


def _rows_equal(a: list[dict], b: list[dict], ordered: bool, order_by: list[dict] | None = None,
                tol: float = 1e-6) -> bool:
    if len(a) != len(b):
        return False
    if sorted(map(_norm, a)) != sorted(map(_norm, b)):
        return False
    if ordered and order_by:
        # 并列值（tie）在 SQL 中顺序不保证：只要结果集相同且整体按排序键有序即视为一致
        return _ordered_ok(a, order_by, tol)
    return True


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
    if _rows_equal(rows, gold_rows, ordered=bool(gold.get("order_by")), order_by=gold.get("order_by")):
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
