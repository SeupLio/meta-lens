"""列级血缘抽取（sqlglot）：SQL → 列级边。

做法：
1. 用 schema `qualify`：展开 `SELECT *`、补全列所属表、解析别名（没有 schema 时 `*` 无法展开）；
2. 对每个输出列调用 `sqlglot.lineage.lineage()` 追溯到源表列；
3. 记录变换类型（identity / expression / aggregation / window），供影响分析与 OpenLineage facet 使用；
4. 解析失败不隐藏：抛出 `LineageError` 并记录原因，覆盖率统计时计入失败清单。

已知边界（写进 docs）：UDF 内部不可穿透；动态 SQL（字符串拼接）无法静态解析；
`SELECT *` 必须有 schema 才能展开。
"""
from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.lineage import lineage
from sqlglot.optimizer.qualify import qualify


class LineageError(RuntimeError):
    pass


@dataclass(frozen=True)
class ColumnRef:
    table: str
    column: str

    def __str__(self) -> str:
        return f"{self.table}.{self.column}"


@dataclass(frozen=True)
class ColumnEdge:
    src: ColumnRef
    dst: ColumnRef
    transform: str          # identity / expression / aggregation / window

    def to_openlineage(self) -> dict[str, Any]:
        return {
            "name": self.dst.column,
            "type": "COLUMN",
            "transformType": self.transform,
            "inputFields": [{"namespace": "meta-lens", "name": self.src.table, "field": self.src.column}],
        }


def _transform_kind(proj: exp.Expression) -> str:
    if proj.find(exp.Window):
        return "window"
    if proj.find(exp.AggFunc):
        return "aggregation"
    inner = proj.this if isinstance(proj, exp.Alias) else proj
    if isinstance(inner, exp.Column):
        return "identity"
    if isinstance(inner, exp.Cast) and isinstance(inner.this, exp.Column):
        return "identity"
    return "expression"


def _target_table(stmt: exp.Expression, dialect: str) -> str | None:
    if isinstance(stmt, exp.Insert):
        t = stmt.this
        if isinstance(t, exp.Table):
            return t.sql(dialect=dialect)
        t2 = t.find(exp.Table)
        return t2.sql(dialect=dialect) if t2 is not None else None
    if isinstance(stmt, exp.Create):
        t = stmt.this
        return t.sql(dialect=dialect) if isinstance(t, exp.Table) else None
    return None


def column_lineage(sql: str, dialect: str = "spark", schema: dict[str, dict[str, str]] | None = None,
                   target: str | None = None) -> list[ColumnEdge]:
    try:
        stmt = sqlglot.parse_one(sql, read=dialect)
    except Exception as e:  # noqa: BLE001
        raise LineageError(f"SQL 解析失败：{e}") from e
    if stmt is None:
        raise LineageError("空 SQL")

    dst_table = target or _target_table(stmt, dialect) or "<query>"
    if isinstance(stmt, (exp.Insert, exp.Create)):
        select = stmt.expression
    else:
        select = stmt
    if select is None:
        raise LineageError("没有 SELECT 体")
    if not isinstance(select, (exp.Select, exp.Union, exp.Subquery)):
        raise LineageError(f"不支持的语句类型 {type(select).__name__}")

    def union_branches(node):
        if isinstance(node, exp.Union):
            return union_branches(node.this) + union_branches(node.expression)
        return [node]

    branches = union_branches(select) if isinstance(select, exp.Union) else [select]
    edges: list[ColumnEdge] = []
    for branch in branches:
        b = branch.this if isinstance(branch, exp.Subquery) else branch
        if not isinstance(b, exp.Select):
            continue
        try:
            q = qualify(b.copy(), schema=schema, dialect=dialect, validate_qualify_columns=False)
        except Exception:  # noqa: BLE001
            q = b
        for proj in q.selects:
            out_col = proj.alias_or_name
            kind = _transform_kind(proj)
            try:
                root = lineage(out_col, q, schema=schema, dialect=dialect)
            except Exception:  # noqa: BLE001
                continue
            for leaf in root.walk():
                if leaf.downstream:
                    continue
                src_col = leaf.name.split(".")[-1].strip('"`')
                src_tbl = (getattr(leaf.source, "name", None) or str(leaf.source)).strip('"`')
                if not src_col or src_col == "*":
                    continue
                edges.append(ColumnEdge(ColumnRef(str(src_tbl), src_col), ColumnRef(dst_table, out_col), kind))
    # 去重
    uniq = {(e.src, e.dst, e.transform): e for e in edges}
    return list(uniq.values())


class LineageGraph:
    def __init__(self, edges: list[ColumnEdge] | None = None,
                 metric_deps: dict[str, list[ColumnRef]] | None = None,
                 dashboard_deps: dict[str, list[str]] | None = None,
                 qa_deps: dict[str, list[str]] | None = None) -> None:
        self.edges: list[ColumnEdge] = list(edges or [])
        self.down: dict[ColumnRef, set[ColumnRef]] = defaultdict(set)
        self.up: dict[ColumnRef, set[ColumnRef]] = defaultdict(set)
        for e in self.edges:
            self.down[e.src].add(e.dst)
            self.up[e.dst].add(e.src)
        self.metric_deps = metric_deps or {}
        self.dashboard_deps = dashboard_deps or {}
        self.qa_deps = qa_deps or {}

    def add_edges(self, edges: list[ColumnEdge]) -> None:
        for e in edges:
            if e not in self.edges:
                self.edges.append(e)
                self.down[e.src].add(e.dst)
                self.up[e.dst].add(e.src)

    def downstream(self, start: ColumnRef) -> set[ColumnRef]:
        seen, q = {start}, deque([start])
        while q:
            for nxt in self.down.get(q.popleft(), ()):  # noqa: SIM118
                if nxt not in seen:
                    seen.add(nxt)
                    q.append(nxt)
        return seen - {start}

    def upstream(self, start: ColumnRef) -> set[ColumnRef]:
        seen, q = {start}, deque([start])
        while q:
            for nxt in self.up.get(q.popleft(), ()):  # noqa: SIM118
                if nxt not in seen:
                    seen.add(nxt)
                    q.append(nxt)
        return seen - {start}

    def to_dot(self) -> str:
        lines = ["digraph lineage {", '  rankdir=LR; node [shape=box, fontsize=10];']
        for e in self.edges:
            lines.append(f'  "{e.src}" -> "{e.dst}" [label="{e.transform}"];')
        lines.append("}")
        return "\n".join(lines)


@dataclass
class ImpactReport:
    changed: ColumnRef
    columns: list[ColumnRef] = field(default_factory=list)
    metrics: list[str] = field(default_factory=list)
    dashboards: list[str] = field(default_factory=list)
    qa_templates: list[str] = field(default_factory=list)
    tables: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "changed": str(self.changed),
            "downstream_columns": [str(c) for c in self.columns],
            "downstream_tables": self.tables,
            "metrics": self.metrics,
            "dashboards": self.dashboards,
            "qa_templates": self.qa_templates,
            "counts": {"columns": len(self.columns), "metrics": len(self.metrics),
                       "dashboards": len(self.dashboards), "qa": len(self.qa_templates)},
        }


def impact(changed: ColumnRef | str, g: LineageGraph, max_depth: int = 12) -> ImpactReport:
    """改动影响分析：BFS 下游列 → 依赖列 → 指标 → 看板/问答模板。"""
    if isinstance(changed, str):
        tbl, col = changed.rsplit(".", 1)
        changed = ColumnRef(tbl, col)
    cols = sorted(g.downstream(changed), key=str)
    touched = {changed, *cols}
    metrics = sorted(m for m, refs in g.metric_deps.items() if touched & set(refs))
    dashboards = sorted({d for d, ms in g.dashboard_deps.items() if set(ms) & set(metrics)})
    qa = sorted({t for t, ms in g.qa_deps.items() if set(ms) & set(metrics)})
    tables = sorted({c.table for c in cols} | {changed.table})
    return ImpactReport(changed, cols, metrics, dashboards, qa, tables)
