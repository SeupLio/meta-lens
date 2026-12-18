"""Deterministic governed analysis workflow with query-backed evidence."""
from __future__ import annotations

from agent.tools import SemanticTools
from agent.verifier import verify_report


def answer_metric_question(session, metric: str, dims: list[str] | None = None,
                           time: dict | None = None) -> dict:
    """Answer from query cells only; never cite a different row for an aggregate.

    Grouped queries return one cited statement per row. Ungrouped queries normally
    return one row; if a backend returns more, every row is cited independently
    instead of being summed and misattributed to the first row.
    """
    tools = SemanticTools(session)
    result = tools.query_metrics({"query": {"metrics": [metric], "group_by": dims or [], "time": time}, "limit": 500})
    rows = result["rows"]
    if not rows:
        return {"answer": "查询成功但没有数据，不能给出数值结论。", "evidence": result, "verified": False,
                "issues": [{"kind": "empty_result", "message": "query returned no rows"}]}

    statements: list[str] = []
    for index, row in enumerate(rows):
        value = row.get(metric)
        if not isinstance(value, (int, float)):
            continue
        label = f"指标 {metric}"
        if dims:
            groups = []
            for dim in dims:
                dim_value = row.get(dim)
                if isinstance(dim_value, (int, float)) and not isinstance(dim_value, bool):
                    # Numeric dimension values are also report numbers: cite them too,
                    # otherwise the verifier correctly flags them as uncited.
                    groups.append(f"{dim}={dim_value} [q:{result['query_id']}:{index}:{dim}]")
                else:
                    groups.append(f"{dim}={dim_value}")
            label += f"（{'、'.join(groups)}）"
        statements.append(f"{label} 为 {value:.4f} [q:{result['query_id']}:{index}:{metric}]")

    if not statements:
        return {"answer": "结果中没有可引用的数值字段。", "evidence": result, "verified": False,
                "issues": [{"kind": "missing_metric", "message": f"metric {metric!r} not found in rows"}]}

    text = "；".join(statements) + "。"
    verified = verify_report(text, {result["query_id"]: rows})
    return {"answer": text, "verified": verified.ok, "issues": [i.__dict__ for i in verified.issues],
            "evidence": result,
            "limitations": ["该流程只引用查询结果单元格，不跨行计算未在结果中出现的合计；比率与因果问题需专门工具。"]}
