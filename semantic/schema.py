"""语义模型的数据结构（Pydantic v2），从 semantic/models/*.yml 加载。

设计目标（与 DESIGN.md 第 3 节一致）：
- 一个指标只有一处权威定义；度量（measure）定义在语义模型上，指标（metric）引用度量。
- 维度带类型与粒度；时间维度支持 day/week/month/quarter/year。
- 实体图表达“多对一”关系：A 的 foreign(entity=e) → B 的 primary(entity=e)。
"""
from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field, model_validator

GRAINS = ("hour", "day", "week", "month", "quarter", "year")
GRAIN_RANK = {g: i for i, g in enumerate(GRAINS)}


class Entity(BaseModel):
    name: str
    type: Literal["primary", "foreign", "unique"]
    expr: str


class Dimension(BaseModel):
    name: str
    type: Literal["categorical", "time", "boolean"] = "categorical"
    expr: str | None = None
    grains: list[str] = Field(default_factory=list)
    description: str = ""

    def expr_on(self, alias: str) -> str:
        raw = self.expr or self.name
        return raw.replace("{t}", alias) if "{t}" in raw else f"{alias}.{raw}"


class Measure(BaseModel):
    """度量：语义模型内可直接聚合的表达式。"""

    name: str
    agg: Literal["sum", "count", "count_distinct", "min", "max", "avg", "count_if"]
    expr: str
    filter: str | None = None          # 度量级过滤（如只统计排位赛），编译为 CASE WHEN / FILTER
    description: str = ""

    model_config = {"frozen": True}

    def expr_on(self, alias: str) -> str:
        return self.expr.replace("{t}", alias) if "{t}" in self.expr else self.expr


class SemanticModel(BaseModel):
    name: str
    table: str
    description: str = ""
    grain: str | None = None            # 该表自身粒度（明细表为 None；汇总表填 day 等）
    entities: list[Entity]
    dimensions: list[Dimension] = Field(default_factory=list)
    measures: list[Measure] = Field(default_factory=list)

    def dimension(self, n: str) -> Dimension:
        for d in self.dimensions:
            if d.name == n:
                return d
        raise KeyError(f"{self.name} 没有维度 {n}")

    def measure(self, n: str) -> Measure:
        for m in self.measures:
            if m.name == n:
                return m
        raise KeyError(f"{self.name} 没有度量 {n}")

    def primary_entity(self, name: str) -> Entity | None:
        for e in self.entities:
            if e.name == name and e.type in ("primary", "unique"):
                return e
        return None


class Metric(BaseModel):
    name: str
    type: Literal["simple", "ratio", "derived", "cumulative", "retention", "share"]
    measure: str | None = None                    # simple: "model.measure"
    numerator: str | None = None                  # ratio
    denominator: str | None = None
    expr: str | None = None                       # derived: 引用其他指标名
    # cumulative
    of: str | None = None                         # 累计哪个指标
    window: int | None = None                     # 滑动窗口（期数），None 表示至今累计
    # share：占比指标（分子 / 窗口内合计），避免“分子分母同名”导致恒等于 1
    partition_by: list[str] = Field(default_factory=list)
    # retention
    entity: str | None = None                     # 留存主体（实体名，如 player）
    activity_model: str | None = None             # 活跃来源语义模型
    day_n: int | None = None                      # 第 N 日留存
    description: str = ""
    owner: str = ""
    format: Literal["number", "percent", "currency", "duration"] = "number"
    tier: Literal["core", "secondary", "experimental"] = "secondary"
    tags: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check(self) -> Metric:
        if self.type == "simple" and not self.measure:
            raise ValueError(f"metric {self.name}: simple 需要 measure")
        if self.type in ("share",) and not self.measure:
            raise ValueError(f"metric {self.name}: share 需要 measure")
        if self.type == "ratio" and not (self.numerator and self.denominator):
            raise ValueError(f"metric {self.name}: ratio 需要 numerator/denominator")
        if self.type == "derived" and not self.expr:
            raise ValueError(f"metric {self.name}: derived 需要 expr")
        if self.type == "cumulative" and not self.of:
            raise ValueError(f"metric {self.name}: cumulative 需要 of")
        if self.type == "retention" and not (self.entity and self.activity_model and self.day_n is not None):
            raise ValueError(f"metric {self.name}: retention 需要 entity/activity_model/day_n")
        return self

    def measure_refs(self, g: SemanticGraph) -> list[str]:
        """返回该指标依赖的 "model.measure" 列表（递归展开派生指标）。"""
        if self.type in ("simple", "share"):
            return [self.measure]  # type: ignore[list-item]
        if self.type == "ratio":
            return [self.numerator, self.denominator]  # type: ignore[list-item]
        if self.type == "derived":
            refs: list[str] = []
            for name in _metric_refs(self.expr or ""):
                refs += g.metric(name).measure_refs(g)
            return refs
        if self.type == "cumulative":
            return g.metric(self.of).measure_refs(g)  # type: ignore[arg-type]
        if self.type == "retention":
            return []
        raise NotImplementedError(self.type)

    def depends_on(self) -> list[str]:
        """直接依赖的指标名（派生/累计）。"""
        if self.type == "derived":
            return _metric_refs(self.expr or "")
        if self.type == "cumulative":
            return [self.of]  # type: ignore[list-item]
        if self.type == "ratio":
            return []
        return []


def _metric_refs(expr: str) -> list[str]:
    """从派生指标表达式里抽取 {metric_name} 占位符。"""
    return re.findall(r"\{([A-Za-z_][A-Za-z0-9_]*)\}", expr)


class Filter(BaseModel):
    dim: str
    op: Literal["in", "not_in", "eq", "ne", "gt", "gte", "lt", "lte", "is_null", "not_null"]
    value: str | int | float | bool | list | None = None


class TimeSpec(BaseModel):
    dimension: str
    grain: str = "day"
    start: str
    end: str | None = None          # 含端点；None 表示到最新

    @model_validator(mode="after")
    def _grain_ok(self) -> TimeSpec:
        if self.grain not in GRAINS:
            raise ValueError(f"unsupported grain {self.grain}")
        return self


class OrderBy(BaseModel):
    metric: str | None = None
    dim: str | None = None
    desc: bool = False


class Having(BaseModel):
    metric: str
    op: Literal["gt", "gte", "lt", "lte", "eq", "ne"]
    value: float


class MetricQuery(BaseModel):
    metrics: list[str]
    group_by: list[str] = Field(default_factory=list)
    time: TimeSpec | None = None
    where: list[Filter] = Field(default_factory=list)
    having: list[Having] = Field(default_factory=list)
    order_by: list[OrderBy] = Field(default_factory=list)
    limit: int | None = None

    @model_validator(mode="after")
    def _non_empty(self) -> MetricQuery:
        if not self.metrics:
            raise ValueError("metrics 不能为空")
        return self


class JoinHop(BaseModel):
    source: str
    target: str
    source_expr: str
    target_expr: str

    def on_sql(self, left: str, right: str) -> str:
        return f"{left}.{self.source_expr} = {right}.{self.target_expr}"


class SemanticGraph:
    """实体图：A.foreign(entity=e) → B.primary(entity=e) 为一条多对一边。

    shared_dimensions：跨模型“同义维度”（例如 dt / region 在多张表里含义与取值域完全一致），
    查询里用任一模型的引用即可，编译器会在每个模型内使用它自己的同名列，不需要 JOIN。
    """

    def __init__(self, models: list[SemanticModel], metrics: list[Metric], domain: str = "",
                 shared: list[str] | None = None) -> None:
        self.domain = domain
        self.shared = set(shared or [])
        self._models = {m.name: m for m in models}
        self._metrics = {m.name: m for m in metrics}
        self._by_entity: dict[str, list[SemanticModel]] = {}
        for m in models:
            for e in m.entities:
                if e.type in ("primary", "unique"):
                    self._by_entity.setdefault(e.name, []).append(m)

    # ---------- 查询 ----------
    @property
    def models(self) -> dict[str, SemanticModel]:
        return self._models

    @property
    def metrics(self) -> dict[str, Metric]:
        return self._metrics

    def model(self, n: str) -> SemanticModel:
        if n not in self._models:
            raise KeyError(f"未知语义模型 {n}")
        return self._models[n]

    def metric(self, n: str) -> Metric:
        if n not in self._metrics:
            raise KeyError(f"未知指标 {n}")
        return self._metrics[n]

    def has_metric(self, n: str) -> bool:
        return n in self._metrics

    def model_by_entity_or_name(self, n: str) -> SemanticModel:
        if n in self._models:
            return self._models[n]
        if n in self._by_entity:
            return self._by_entity[n][0]
        raise KeyError(f"未知模型或实体 {n}")

    # ---------- 关系 ----------
    def many_to_one_path(self, src: SemanticModel, dst: SemanticModel, max_hops: int = 3) -> list[JoinHop] | None:
        """BFS，只沿 foreign→primary 方向走。返回 None 表示不可达（或只能经一对多到达）。"""
        from collections import deque

        if src.name == dst.name:
            return []
        q: deque[tuple[SemanticModel, list[JoinHop]]] = deque([(src, [])])
        seen = {src.name}
        while q:
            cur, path = q.popleft()
            if len(path) >= max_hops:
                continue
            for fe in (e for e in cur.entities if e.type == "foreign"):
                for m in self._by_entity.get(fe.name, []):
                    pe = m.primary_entity(fe.name)
                    if pe and m.name not in seen:
                        hop = JoinHop(source=cur.name, target=m.name, source_expr=fe.expr, target_expr=pe.expr)
                        if m.name == dst.name:
                            return path + [hop]
                        seen.add(m.name)
                        q.append((m, path + [hop]))
        return None

    def reachable_models(self, src: SemanticModel) -> list[str]:
        out = []
        for name, m in self._models.items():
            if name != src.name and self.many_to_one_path(src, m) is not None:
                out.append(name)
        return out

    def resolve_dim(self, ref: str) -> tuple[SemanticModel, Dimension]:
        """解析 "model__dim" 或 "entity__dim"。"""
        if "__" not in ref:
            raise KeyError(f"维度引用需要 <model>__<dim> 形式：{ref}")
        prefix, dim = ref.split("__", 1)
        model = self.model_by_entity_or_name(prefix)
        return model, model.dimension(dim)

    def metrics_by_model(self) -> dict[str, list[str]]:
        out: dict[str, set[str]] = {}
        for name, m in self._metrics.items():
            for ref in m.measure_refs(self):
                out.setdefault(ref.split(".")[0], set()).add(name)
        return {k: sorted(v) for k, v in out.items()}
