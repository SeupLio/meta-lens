"""MetricQL 语义层编译器：MetricQuery → SQL。

核心保证（面试必讲，也是本项目的技术核心）：
1. **防扇出**：每个度量先在“自己的语义模型”内聚合到请求粒度，再在模型之间按请求维度连接。
   维度只能沿 foreign→primary（多对一）方向从别的模型引入；遇到一对多直接拒绝编译。
2. **比率后算**：ratio 指标的分子、分母各自聚合，外层再相除（NULLIF 防除零）。
3. **过滤下推**：过滤条件下推到其所属模型的子查询。
4. **方言无关**：用 sqlglot 构造 AST，最后 transpile 到 duckdb / spark / starrocks / trino。
5. **非可加度量保护**：count_distinct 在预聚合表上被请求到更粗粒度时拒绝编译（否则会被错误相加）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import sqlglot
from sqlglot import exp

from .schema import (
    GRAIN_RANK,
    Dimension,
    Filter,
    Measure,
    Metric,
    MetricQuery,
    SemanticGraph,
    SemanticModel,
)

AGG_FN = {"sum": "SUM", "count": "COUNT", "min": "MIN", "max": "MAX", "avg": "AVG"}
DIALECTS = {"duckdb": "duckdb", "spark": "spark", "starrocks": "starrocks", "trino": "trino", "mysql": "mysql"}


class CompileError(ValueError):
    """语义层拒绝编译（口径不合法 / 会扇出 / 引用不存在）。"""


@dataclass
class ResolvedDim:
    alias: str                  # 输出列名，例如 hero__hero_name
    owner: SemanticModel
    dim: Dimension
    grain: str | None = None
    ref: str = ""

    @property
    def is_time(self) -> bool:
        return self.dim.type == "time" or self.grain is not None


@dataclass
class SubqueryPlan:
    model: str
    sql: str
    measures: list[str] = field(default_factory=list)
    dims: list[str] = field(default_factory=list)
    joins: list[str] = field(default_factory=list)
    pushed_filters: list[str] = field(default_factory=list)


@dataclass
class CompilePlan:
    domain: str
    dialect: str
    sql: str
    subqueries: list[SubqueryPlan]
    metrics: list[str]
    dims: list[str]
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "domain": self.domain,
            "dialect": self.dialect,
            "sql": self.sql,
            "metrics": self.metrics,
            "dims": self.dims,
            "subqueries": [s.__dict__ for s in self.subqueries],
            "notes": self.notes,
        }


class MetricCompiler:
    def __init__(self, graph: SemanticGraph) -> None:
        self.g = graph

    # ------------------------------------------------------------------ API
    def compile(self, q: MetricQuery, dialect: str = "spark") -> str:
        return self.compile_plan(q, dialect).sql

    def compile_json(self, payload: dict | str, dialect: str = "spark") -> str:
        import json

        if isinstance(payload, str):
            payload = json.loads(payload)
        return self.compile(MetricQuery.model_validate(payload), dialect)

    # ------------------------------------------------------------- 主流程
    def compile_plan(self, q: MetricQuery, dialect: str = "spark") -> CompilePlan:
        if dialect not in DIALECTS:
            raise CompileError(f"不支持的方言 {dialect}，可选 {list(DIALECTS)}")
        metrics = [self.g.metric(m) for m in q.metrics]
        retention = [m for m in metrics if m.type == "retention"]
        if retention:
            if len(metrics) > 1:
                raise CompileError("retention 指标需要单独查询（队列口径与其他指标不可同图）")
            self._check_retention_constraints(retention[0], q)
            return self._compile_retention(retention[0], q, dialect)

        dims = self._resolve_dims(q)
        measures = self._required_measures(metrics)
        self._check_additivity(measures, dims, q)
        self._check_filter_reachability(measures, q)

        subqueries: dict[str, exp.Select] = {}
        plans: list[SubqueryPlan] = []
        for model_name, ms in measures.items():
            model = self.g.model(model_name)
            sub, plan = self._aggregate_subquery(model, ms, dims, q)
            subqueries[model_name] = sub
            plans.append(plan)

        outer = self._join_and_project(subqueries, dims, metrics, q)
        sql = outer.sql(dialect=DIALECTS[dialect], pretty=True)
        notes = []
        if len(subqueries) > 1:
            notes.append(f"跨 {len(subqueries)} 个语义模型：各模型先聚合到请求粒度，再 FULL OUTER JOIN")
        if any(m.type == "ratio" for m in metrics):
            notes.append("比率指标在聚合后于外层相除，避免“先除再平均”")
        return CompilePlan(self.g.domain, dialect, sql, plans, [m.name for m in metrics],
                           [d.alias for d in dims], notes)

    # ------------------------------------------------------- 维度解析与校验
    def _resolve_dims(self, q: MetricQuery) -> list[ResolvedDim]:
        dims: list[ResolvedDim] = []
        if q.time:
            owner, dim = self.g.resolve_dim(q.time.dimension)
            if dim.type != "time" and not dim.grains:
                raise CompileError(f"{q.time.dimension} 不是时间维度")
            if dim.grains and q.time.grain not in dim.grains:
                raise CompileError(f"{q.time.dimension} 不支持粒度 {q.time.grain}，可选 {dim.grains}")
            dims.append(ResolvedDim(f"{q.time.dimension}__{q.time.grain}", owner, dim, q.time.grain,
                                    q.time.dimension))
        for ref in q.group_by:
            owner, dim = self.g.resolve_dim(ref)
            if any(d.alias == ref for d in dims):
                continue
            dims.append(ResolvedDim(ref, owner, dim, None, ref))
        return dims

    def _required_measures(self, metrics: list[Metric]) -> dict[str, list[Measure]]:
        out: dict[str, list[Measure]] = {}
        for m in metrics:
            for ref in m.measure_refs(self.g):
                model_name, meas_name = ref.split(".")
                meas = self.g.model(model_name).measure(meas_name)
                bucket = out.setdefault(model_name, [])
                if meas not in bucket:
                    bucket.append(meas)
        if not out:
            raise CompileError("没有可聚合的度量（retention 指标请单独查询）")
        return out

    def _check_additivity(self, measures: dict[str, list[Measure]], dims: list[ResolvedDim],
                          q: MetricQuery) -> None:
        """count_distinct 不可加：语义模型若已是汇总表，请求到更粗粒度会算错，必须拒绝。"""
        for model_name, ms in measures.items():
            model = self.g.model(model_name)
            if not model.grain:
                continue
            need = [d for d in dims if d.is_time and d.owner.name == model.name]
            for d in need:
                assert d.grain is not None
                if GRAIN_RANK[d.grain] > GRAIN_RANK.get(model.grain, 0):
                    non_additive = [m.name for m in ms if m.agg == "count_distinct"]
                    if non_additive:
                        raise CompileError(
                            f"模型 {model_name} 粒度为 {model.grain}，count_distinct 度量 {non_additive} "
                            f"不能在 {d.grain} 粒度上直接聚合（会重复计数）；请改用明细模型或在该粒度预聚合")

    def _check_filter_reachability(self, measures: dict[str, list[Measure]], q: MetricQuery) -> None:
        """Reject constraints that cannot be applied to every participating model.

        Silently dropping a filter from one subquery can change both the joined
        row set and metric values while still returning plausible SQL. The safe
        contract is to fail compilation instead.
        """
        constraints: list[tuple[str, Any]] = [("where", f.dim) for f in q.where]
        if q.time:
            constraints.append(("time", q.time.dimension))
        for kind, ref in constraints:
            owner, _ = self.g.resolve_dim(ref)
            unreachable = [name for name in measures
                           if owner.name != name and self.g.many_to_one_path(self.g.model(name), owner) is None]
            if unreachable:
                raise CompileError(
                    f"{kind} 维度 {ref} 无法从参与模型 {unreachable} 经多对一关系到达；"
                    "为避免静默丢失过滤条件，已拒绝编译")

    def _check_retention_constraints(self, metric: Metric, q: MetricQuery) -> None:
        unsupported = {
            "group_by": bool(q.group_by),
            "where": bool(q.where),
            "having": bool(q.having),
            "order_by": bool(q.order_by),
            "limit": bool(q.limit),
        }
        active = [name for name, present in unsupported.items() if present]
        if active:
            raise CompileError(
                f"retention 指标 {metric.name} 当前只支持 time 范围，不支持 {active}；"
                "请先在明细模型上计算，或扩展 retention 编译器")

    # ------------------------------------------------------- 单模型聚合子查询
    def _aggregate_subquery(self, model: SemanticModel, ms: list[Measure], dims: list[ResolvedDim],
                            q: MetricQuery) -> tuple[exp.Select, SubqueryPlan]:
        sel = exp.select().from_(exp.alias_(exp.to_table(model.table), "t", table=True))
        joins: list[tuple[str, exp.Expression]] = []      # (alias, on)
        joined: dict[str, list[str]] = {}                 # model -> 连接键（本模型侧表达式）
        group_exprs: list[exp.Expression] = []
        out_aliases: list[str] = []

        for d in dims:
            src = self._dim_source_in(model, d, joins, joined)
            if d.grain:
                src = self._trunc(d.grain, src)
            sel = sel.select(exp.alias_(src, d.alias))
            group_exprs.append(src)
            out_aliases.append(d.alias)

        for m in ms:
            sel = sel.select(exp.alias_(self._agg(m), f"{model.name}__{m.name}"))

        pushed: list[str] = []
        for f in q.where:
            owner, dim = self.g.resolve_dim(f.dim)
            if owner.name == model.name or self.g.many_to_one_path(model, owner) is not None:
                source = self._dim_source_in(model, ResolvedDim(f.dim, owner, dim, None, f.dim), joins, joined)
                sel = sel.where(self._filter_expr(source, f))
                pushed.append(f.dim)
            else:
                raise CompileError(f"过滤维度 {f.dim} 无法从模型 {model.name} 到达，拒绝静默丢弃")

        if q.time:
            owner, dim = self.g.resolve_dim(q.time.dimension)
            reachable = owner.name == model.name or self.g.many_to_one_path(model, owner) is not None
            if reachable:
                tcol = self._dim_source_in(model, ResolvedDim(q.time.dimension, owner, dim, None,
                                                              q.time.dimension), joins, joined)
                low = exp.Literal.string(q.time.start)
                if q.time.end:
                    sel = sel.where(exp.Between(this=tcol, low=low, high=exp.Literal.string(q.time.end)))
                else:
                    sel = sel.where(exp.GTE(this=tcol, expression=low))
            else:
                raise CompileError(f"时间维度 {q.time.dimension} 无法从模型 {model.name} 到达，拒绝静默丢弃")

        # JOIN 必须在 select/where 之后统一挂上：sqlglot 的 join() 返回新节点，原地调用会丢失
        for alias, on in joins:
            sel = sel.join(exp.alias_(exp.to_table(self.g.model(alias).table), alias, table=True),
                           on=on, join_type="LEFT")

        if group_exprs:
            sel = sel.group_by(*group_exprs)

        plan = SubqueryPlan(model=model.name, sql=sel.sql(dialect="duckdb", pretty=True),
                            measures=[m.name for m in ms], dims=out_aliases,
                            joins=[f"{k}:{','.join(v)}" for k, v in joined.items()], pushed_filters=pushed)
        return sel, plan

    def _dim_source_in(self, model: SemanticModel, d: ResolvedDim, joins: list[tuple[str, exp.Expression]],
                       joined: dict[str, list[str]]) -> exp.Expression:
        """返回维度在 model 子查询中的表达式；必要时登记 LEFT JOIN（只允许多对一）。"""
        if d.owner.name == model.name:
            return self._parse(d.dim.expr_on("t"))
        # 同义维度：两张表里同名且语义一致（如 dt），直接用本模型的列，不需要 JOIN
        if d.dim.name in self.g.shared:
            own = next((x for x in model.dimensions if x.name == d.dim.name), None)
            if own is not None:
                return self._parse(own.expr_on("t"))
        path = self.g.many_to_one_path(model, d.owner)
        if path is None:
            raise CompileError(
                f"维度 {d.alias} 无法从 {model.name} 经多对一关系到达（会扇出）；"
                f"请改为从 {d.owner.name} 侧定义指标，或先在数仓里打平")
        for hop in path:
            if hop.target not in joined:
                left = "t" if hop.source == model.name else hop.source
                on = self._parse(f"{left}.{hop.source_expr} = {hop.target}.{hop.target_expr}")
                joins.append((hop.target, on))
                joined[hop.target] = [hop.source_expr, hop.target_expr]
        return exp.column(d.dim.expr or d.dim.name, table=d.owner.name)

    @staticmethod
    def _qualify_source(expression: exp.Expression, alias: str) -> exp.Expression:
        """Bind unqualified measure columns to the fact alias, avoiding JOIN ambiguity."""
        return expression.transform(
            lambda node: exp.column(node.name, table=alias)
            if isinstance(node, exp.Column) and not node.table else node
        )

    def _agg(self, m: Measure) -> exp.Expression:
        inner = self._qualify_source(self._parse(m.expr_on("t")), "t")
        cond = self._qualify_source(self._parse(m.filter.replace("{t}", "t")), "t") if m.filter else None
        if m.agg == "count_distinct":
            if cond is not None:
                inner = exp.Case(ifs=[exp.If(this=cond, true=inner)])
            return exp.Count(this=exp.Distinct(expressions=[inner]))
        if m.agg == "count_if":
            return exp.func("SUM", exp.Case(ifs=[exp.If(this=cond or inner, true=exp.Literal.number(1))],
                                            default=exp.Literal.number(0)))
        if cond is not None:
            if m.agg in ("sum", "count"):
                inner = exp.Case(ifs=[exp.If(this=cond, true=inner)], default=exp.Literal.number(0))
            else:
                inner = exp.Case(ifs=[exp.If(this=cond, true=inner)])
        if m.agg == "count" and m.expr.strip() == "1":
            return exp.Count(this=exp.Literal.number(1)) if cond is None else exp.func("SUM", inner)
        return exp.func(AGG_FN[m.agg], inner)

    # --------------------------------------------------------- 外层连接与投影
    def _join_and_project(self, subs: dict[str, exp.Select], dims: list[ResolvedDim],
                          metrics: list[Metric], q: MetricQuery) -> exp.Select:
        names = list(subs)
        base = names[0]
        sel = exp.select().from_(exp.alias_(exp.Subquery(this=subs[base]), base, table=True))
        for other in names[1:]:
            on = (exp.and_(*[exp.EQ(this=exp.column(d.alias, table=base),
                                    expression=exp.column(d.alias, table=other)) for d in dims])
                  if dims else exp.true())
            sel = sel.join(exp.alias_(exp.Subquery(this=subs[other]), other, table=True),
                           on=on, join_type="FULL OUTER")
        for d in dims:
            cols = [exp.column(d.alias, table=n) for n in names]
            sel = sel.select(exp.alias_(exp.func("COALESCE", *cols) if len(cols) > 1 else cols[0], d.alias))
        for m in metrics:
            sel = sel.select(exp.alias_(self._metric_expr(m, dims), m.name))

        if q.having:
            wrapped = exp.select("*").from_(exp.alias_(exp.Subquery(this=sel), "_m", table=True))
            for h in q.having:
                if not self.g.has_metric(h.metric):
                    raise CompileError(f"having 引用了未知指标 {h.metric}")
                op = {"gt": exp.GT, "gte": exp.GTE, "lt": exp.LT, "lte": exp.LTE,
                      "eq": exp.EQ, "ne": exp.NEQ}[h.op]
                wrapped = wrapped.where(op(this=exp.column(h.metric), expression=exp.Literal.number(h.value)))
            sel = wrapped

        order_cols: list[exp.Ordered] = []
        for o in q.order_by:
            key = o.metric or o.dim
            if key is None:
                continue
            order_cols.append(exp.Ordered(this=exp.column(key), desc=o.desc))
        if not order_cols and dims:
            order_cols = [exp.Ordered(this=exp.column(dims[0].alias), desc=False)]
        for oc in order_cols:
            sel = sel.order_by(oc)
        if q.limit:
            sel = sel.limit(q.limit)
        return sel

    # ------------------------------------------------------------- 指标表达式
    def _metric_expr(self, m: Metric, dims: list[ResolvedDim] | None = None,
                     _stack: tuple[str, ...] = ()) -> exp.Expression:
        if m.name in _stack:
            raise CompileError(f"指标存在循环依赖：{' -> '.join(_stack + (m.name,))}")

        def col(measure_ref: str) -> exp.Expression:
            model, name = measure_ref.split(".")
            return exp.column(f"{model}__{name}", table=model)

        if m.type == "simple":
            return col(m.measure)  # type: ignore[arg-type]
        if m.type == "ratio":
            num = exp.Cast(this=col(m.numerator), to=exp.DataType.build("DOUBLE"))  # type: ignore[arg-type]
            den = exp.Cast(this=col(m.denominator), to=exp.DataType.build("DOUBLE"))  # type: ignore[arg-type]
            return exp.Div(this=num, expression=exp.func("NULLIF", den, exp.Literal.number(0)))
        if m.type == "share":
            base = exp.Cast(this=col(m.measure), to=exp.DataType.build("DOUBLE"))  # type: ignore[arg-type]
            part: list[exp.Expression] = []
            for ref in m.partition_by:
                part.append(exp.column(self._dim_alias(ref, dims)))
            win = exp.Window(this=exp.func("SUM", base), partition_by=part or None,
                             order=None) if part else exp.Window(this=exp.func("SUM", base))
            return exp.Div(this=base, expression=exp.func("NULLIF", win, exp.Literal.number(0)))
        if m.type == "derived":
            tree = self._parse_metric_expr(m.expr or "")
            return tree.transform(lambda n: self._metric_expr(self.g.metric(n.name), dims, _stack + (m.name,))
                                  if isinstance(n, exp.Column) and self.g.has_metric(n.name) else n)
        if m.type == "cumulative":
            if not dims:
                raise CompileError("cumulative 指标需要时间维度")
            time_dims = [d for d in dims if d.is_time]
            if not time_dims:
                raise CompileError("cumulative 指标需要时间维度（time.grain）")
            tdim = time_dims[0]
            base = self._metric_expr(self.g.metric(m.of), dims, _stack + (m.name,))  # type: ignore[arg-type]
            others = [exp.column(d.alias) for d in dims if d.alias != tdim.alias]
            order = exp.Order(expressions=[exp.Ordered(this=exp.column(tdim.alias), desc=False)])
            if m.window:
                frame = exp.WindowSpec(kind="ROWS", start=str(int(m.window)), start_side="PRECEDING",
                                       end="CURRENT ROW")
                return exp.Window(this=exp.func("SUM", base), partition_by=others or None,
                                  order=order, spec=frame)
            return exp.Window(this=exp.func("SUM", base), partition_by=others or None, order=order)
        raise CompileError(f"指标类型 {m.type} 不能直接投影")

    @staticmethod
    def _dim_alias(ref: str, dims: list[ResolvedDim] | None) -> str:
        if dims:
            for d in dims:
                if d.ref == ref or d.alias == ref:
                    return d.alias
            for d in dims:
                if d.alias.startswith(ref + "__"):
                    return d.alias
        return ref

    # --------------------------------------------------------------- retention
    def _compile_retention(self, m: Metric, q: MetricQuery, dialect: str) -> CompilePlan:
        """队列留存：cohort = 实体在全历史上的首次活跃日；retention_dN = |活跃于 c+N| / |cohort|。"""
        if not q.time:
            raise CompileError("retention 指标必须带时间范围（作为 cohort 区间）")
        act = self.g.model(m.activity_model)  # type: ignore[arg-type]
        ent = next((e for e in act.entities if e.name == m.entity and e.type == "foreign"), None)
        if ent is None:
            raise CompileError(f"{act.name} 上没有实体 {m.entity}")
        time_dim = None
        for d in act.dimensions:
            if d.type == "time":
                time_dim = d
                break
        if time_dim is None:
            raise CompileError(f"{act.name} 缺少时间维度")
        dcol = time_dim.expr or time_dim.name
        n = int(m.day_n or 0)
        sql = f"""
WITH activity AS (
  SELECT DISTINCT {ent.expr} AS entity_id, CAST({dcol} AS DATE) AS d
  FROM {act.table}
),
first_seen AS (
  SELECT entity_id, MIN(d) AS cohort_d
  FROM activity GROUP BY entity_id
),
cohort AS (
  SELECT f.entity_id, f.cohort_d
  FROM first_seen f
  WHERE f.cohort_d BETWEEN DATE '{q.time.start}' AND DATE '{q.time.end}'
),
ret AS (
  SELECT c.cohort_d AS dt,
         COUNT(DISTINCT c.entity_id) AS cohort_size,
         COUNT(DISTINCT CASE WHEN a.d = c.cohort_d + INTERVAL '{n}' DAY THEN c.entity_id END) AS retained
  FROM cohort c
  LEFT JOIN activity a ON a.entity_id = c.entity_id
  GROUP BY c.cohort_d
)
SELECT dt, cohort_size, retained,
       CAST(retained AS DOUBLE) / NULLIF(cohort_size, 0) AS {m.name}
FROM ret
ORDER BY dt
""".strip()
        stmt = sqlglot.parse_one(sql, read="duckdb")
        rendered = stmt.sql(dialect=DIALECTS[dialect], pretty=True)
        plan = SubqueryPlan(model=act.name, sql=rendered, measures=[], dims=["dt"],
                            joins=[], pushed_filters=[])
        return CompilePlan(self.g.domain, dialect, rendered, [plan], [m.name], ["dt"],
                           ["留存口径：全历史首次活跃日为 cohort，左连接第 N 日活动"])

    # ------------------------------------------------------------------ utils
    @staticmethod
    def _trunc(grain: str, expr: exp.Expression) -> exp.Expression:
        """统一用 date_trunc('<grain>', x)：Spark 的 trunc() 不支持 WEEK，必须走 date_trunc。"""
        return exp.Anonymous(this="date_trunc", expressions=[exp.Literal.string(grain), expr])

    @staticmethod
    def _parse_metric_expr(expr: str) -> exp.Expression:
        """派生指标表达式里的 {metric_name} 先还原成裸标识符再解析（否则会被当成 STRUCT 字面量）。"""
        import re

        return MetricCompiler._parse(re.sub(r"\{([A-Za-z_][A-Za-z0-9_]*)\}", r"\1", expr))

    @staticmethod
    def _parse(sql: str) -> exp.Expression:
        try:
            return sqlglot.parse_one(sql)
        except Exception as e:  # noqa: BLE001
            raise CompileError(f"表达式解析失败：{sql!r}（{e}）") from e

    def _filter_expr(self, col: exp.Expression, f: Filter) -> exp.Expression:
        op = f.op
        if op in ("is_null", "not_null"):
            return exp.Is(this=col, expression=exp.Null()) if op == "is_null" else \
                exp.Not(this=exp.Is(this=col, expression=exp.Null()))
        vals = f.value if isinstance(f.value, list) else [f.value]
        lits = [self._literal(v) for v in vals]
        if op == "in":
            return exp.In(this=col, expressions=lits)
        if op == "not_in":
            return exp.Not(this=exp.In(this=col, expressions=lits))
        fn = {"eq": exp.EQ, "ne": exp.NEQ, "gt": exp.GT, "gte": exp.GTE,
              "lt": exp.LT, "lte": exp.LTE}[op]
        return fn(this=col, expression=lits[0])

    @staticmethod
    def _literal(v: Any) -> exp.Expression:
        if isinstance(v, bool):
            return exp.Boolean(this=v)
        if isinstance(v, (int, float)):
            return exp.Literal.number(v)
        if v is None:
            return exp.Null()
        return exp.Literal.string(str(v))


def metric_lineage(graph: SemanticGraph, metric: str) -> dict[str, Any]:
    """指标的依赖树（供指标卡与血缘模块使用）。"""
    m = graph.metric(metric)
    node: dict[str, Any] = {"metric": metric, "type": m.type, "measures": m.measure_refs(graph)}
    deps = m.depends_on()
    if deps:
        node["depends_on"] = [metric_lineage(graph, d) for d in deps]
    if m.type == "ratio":
        node["formula"] = f"{m.numerator} / {m.denominator}"
    return node
