"""指标卡：一个指标一张卡，字段齐全（定义/口径/上游/血缘/质量/变更历史）。

卡片的用途：
1. 指标平台展示（metric_platform/build/index.html）；
2. Data Agent 的 describe_metric 工具返回它（让模型知道口径而不是猜）；
3. 血缘与影响分析的锚点（指标 → 度量 → 表/列）。
"""
from __future__ import annotations

import datetime as dt
import json
import re
import subprocess
from typing import Any

from semantic.schema import Metric, SemanticGraph

COL_RE = re.compile(r"\b([a-z_][a-z0-9_]*)\b")


def _upstream(g: SemanticGraph, m: Metric) -> dict[str, Any]:
    tables: list[str] = []
    columns: list[str] = []
    measures: list[dict[str, Any]] = []
    for ref in m.measure_refs(g):
        model_name, meas_name = ref.split(".")
        model = g.model(model_name)
        meas = model.measure(meas_name)
        tables.append(model.table)
        measures.append({"ref": ref, "agg": meas.agg, "expr": meas.expr, "filter": meas.filter})
        for c in COL_RE.findall(meas.expr):
            if c not in ("case", "when", "then", "else", "end", "and", "or", "null", "true", "false", "cast", "as"):
                columns.append(f"{model.table}.{c}")
    if not tables and m.type == "retention":
        activity = g.model(m.activity_model)
        tables.append(activity.table)
        measures.append({"ref": f"{activity.name}.retention_activity", "agg": "count_distinct",
                         "expr": activity.entities[0].expr if activity.entities else "*", "filter": None})
    return {"tables": sorted(set(tables)), "columns": sorted(set(columns)), "measures": measures}


def _definition(m: Metric) -> str:
    if m.type == "simple":
        return f"直接取度量 {m.measure} 的聚合值"
    if m.type == "ratio":
        return f"{m.numerator} / {m.denominator}（分子分母各自聚合后相除，NULLIF 防除零）"
    if m.type == "derived":
        return f"派生：{m.expr}（引用其他指标，按指标口径递归展开）"
    if m.type == "share":
        return f"{m.measure} 在 {m.partition_by or '全结果集'} 窗口内的占比（窗口合计做分母）"
    if m.type == "cumulative":
        return f"{m.of} 沿时间维度累计" + (f"（滑动窗口 {m.window} 期）" if m.window else "（至今累计）")
    if m.type == "retention":
        return f"{m.entity} 的 {m.day_n} 日队列留存：全历史首次活跃为 cohort，第 {m.day_n} 日回访占比"
    return m.type


def _change_history(path: str = "semantic/models") -> list[dict[str, str]]:
    try:
        out = subprocess.run(["git", "log", "-5", "--format=%h|%ad|%s", "--date=short", "--", path],
                             capture_output=True, text=True, timeout=10,
                             cwd=str(__import__("common.paths", fromlist=["ROOT"]).ROOT)).stdout.strip()
        return [dict(zip(("commit", "date", "subject"), line.split("|", 2), strict=False))
                for line in out.splitlines() if line]
    except Exception:  # noqa: BLE001
        return []


def build_card(g: SemanticGraph, name: str) -> dict[str, Any]:
    m = g.metric(name)
    up = _upstream(g, m)
    card = {
        "name": m.name,
        "domain": g.domain,
        "type": m.type,
        "description": m.description or f"{m.name}：{_definition(m)}",
        "owner": m.owner,
        "format": m.format,
        "tier": m.tier,
        "tags": m.tags,
        "definition": _definition(m),
        "formula": m.expr or (f"{m.numerator} / {m.denominator}" if m.type == "ratio" else None),
        "upstream": up,
        "depends_on": m.depends_on(),
        "dimensions": sorted({f"{mo.name}__{d.name}" for mo in g.models.values() for d in mo.dimensions}),
        "quality": _quality(g, m),
        "change_history": _change_history(),
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
    }
    card["complete"] = is_complete(card)
    card["missing"] = missing_fields(card)
    return card


def _quality(g: SemanticGraph, m: Metric) -> list[dict[str, str]]:
    rules = []
    if m.type == "ratio":
        rules.append({"rule": "denominator_nonzero", "detail": "分母为 0 时返回 NULL 而不是报错"})
        rules.append({"rule": "range_0_1", "detail": "比率结果应落在 [0,1]（留存/占比类同理）"})
    if m.type in ("simple", "share"):
        rules.append({"rule": "non_negative", "detail": "计数类指标不应为负"})
    if m.type == "cumulative":
        rules.append({"rule": "monotonic", "detail": "累计值随时间单调不减"})
    return rules


REQUIRED = ("name", "description", "owner", "format", "definition", "upstream")


def missing_fields(card: dict[str, Any]) -> list[str]:
    miss = [k for k in REQUIRED if not card.get(k)]
    if not card["upstream"].get("tables"):
        miss.append("upstream.tables")
    if not card["upstream"].get("measures") and card["type"] != "retention":
        miss.append("upstream.measures")
    return miss


def is_complete(card: dict[str, Any]) -> bool:
    return not missing_fields(card)


def canonical_query(g: SemanticGraph, name: str) -> dict[str, Any]:
    """给指标生成一个能跑的最小查询（用于卡片里展示“计算 SQL”）。"""
    m = g.metric(name)
    if m.type == "retention":
        return {"metrics": [name], "time": {"dimension": f"{m.activity_model}__dt", "grain": "day",
                                            "start": "2026-01-01", "end": "2026-01-31"}}
    return {"metrics": [name], "limit": 10}


def card_json(g: SemanticGraph, name: str) -> str:
    return json.dumps(build_card(g, name), ensure_ascii=False, indent=2)
