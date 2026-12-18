"""方言转译与编译器健壮性测试。"""
from __future__ import annotations

import pathlib
import sys

import pytest
import sqlglot

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3]))

from semantic.compiler import CompileError, MetricCompiler, metric_lineage  # noqa: E402
from semantic.loader import load_domain  # noqa: E402
from semantic.schema import (  # noqa: E402
    Dimension,
    Entity,
    Measure,
    Metric,
    MetricQuery,
    SemanticGraph,
    SemanticModel,
)

Q = {"metrics": ["win_rate", "picks"], "group_by": ["hero__hero_name", "player_match__region"],
     "time": {"dimension": "player_match__dt", "grain": "week", "start": "2026-06-01", "end": "2026-06-30"},
     "where": [{"dim": "player_match__game_mode", "op": "in", "value": [22, 1]}],
     "order_by": [{"metric": "picks", "desc": True}], "limit": 10}


@pytest.fixture(scope="module")
def compiler():
    return MetricCompiler(load_domain("game"))


@pytest.mark.parametrize("dialect", ["duckdb", "spark", "starrocks", "trino"])
def test_dialect_sql_is_parseable(compiler, dialect):
    sql = compiler.compile(MetricQuery.model_validate(Q), dialect)
    # 生成物必须能被同方言重新解析（防止拼出语法错误的 SQL）
    parsed = sqlglot.parse(sql, read=dialect if dialect != "starrocks" else "mysql")
    assert parsed and parsed[0] is not None
    assert "NULLIF" in sql.upper()
    assert "DATE_TRUNC" in sql.upper() or "date_trunc" in sql


def test_filter_is_pushed_down(compiler):
    plan = compiler.compile_plan(MetricQuery.model_validate(Q), "duckdb").to_dict()
    assert any("game_mode" in f for sq in plan["subqueries"] for f in sq["pushed_filters"])


def test_plan_explains_aggregate_then_join(compiler):
    query = {"metrics": ["picks", "match_count"], "group_by": ["player_match__dt"]}
    plan = compiler.compile_plan(MetricQuery.model_validate(query), "duckdb").to_dict()
    # 每个子查询内部都有 GROUP BY（先在模型内聚合）
    for sq in plan["subqueries"]:
        assert "GROUP BY" in sq["sql"].upper()
    assert "FULL OUTER JOIN" in plan["sql"].upper()


def test_metric_lineage_tree(compiler):
    tree = metric_lineage(compiler.g, "kills_per_match")
    assert tree["type"] == "derived"
    names = {d["metric"] for d in tree["depends_on"]}
    assert names == {"kills", "matches"}


def test_cycle_detection():
    bad = """
domain: bad
semantic_models:
  - name: m
    table: lake.t
    entities: [{name: e, type: primary, expr: id}]
    dimensions: [{name: dt, type: time, expr: dt, grains: [day]}]
    measures: [{name: c, agg: count, expr: "1"}]
metrics:
  - {name: a, type: derived, expr: "{b} + 1", owner: t}
  - {name: b, type: derived, expr: "{a} + 1", owner: t}
"""
    import tempfile

    with tempfile.NamedTemporaryFile("w", suffix=".yml", delete=False, encoding="utf-8") as f:
        f.write(bad)
        path = f.name
    with pytest.raises(ValueError):
        load_domain.__globals__["load_graph"](path)


def test_unknown_metric_rejected(compiler):
    with pytest.raises(KeyError):
        compiler.compile(MetricQuery.model_validate({"metrics": ["no_such_metric"]}), "duckdb")


def test_retention_requires_time(compiler):
    with pytest.raises(CompileError):
        compiler.compile(MetricQuery.model_validate({"metrics": ["player_retention_d7"]}), "duckdb")


def test_unreachable_filter_is_rejected_instead_of_silently_dropped(compiler):
    q = MetricQuery.model_validate({
        "metrics": ["picks", "match_count"],
        "where": [{"dim": "hero__primary_attr", "op": "eq", "value": "agi"}],
    })
    with pytest.raises(CompileError, match="拒绝编译"):
        compiler.compile(q, "duckdb")


def test_unreachable_time_is_rejected_instead_of_silently_dropped():
    models = [
        SemanticModel(name="facts", table="lake.dwd.facts",
                      entities=[Entity(name="fact", type="primary", expr="id")],
                      dimensions=[Dimension(name="dt", type="time", expr="dt", grains=["day"])],
                      measures=[Measure(name="n", agg="count", expr="1")]),
        SemanticModel(name="dims", table="lake.dim.dims",
                      entities=[Entity(name="dim", type="primary", expr="id")],
                      dimensions=[Dimension(name="event_dt", type="time", expr="event_dt", grains=["day"])],
                      measures=[Measure(name="n", agg="count", expr="1")]),
    ]
    metrics = [Metric(name="fact_count", type="simple", measure="facts.n"),
               Metric(name="dim_count", type="simple", measure="dims.n")]
    compiler = MetricCompiler(SemanticGraph(models, metrics, domain="custom"))
    q = MetricQuery.model_validate({
        "metrics": ["fact_count", "dim_count"],
        "time": {"dimension": "dims__event_dt", "grain": "day", "start": "2026-06-01", "end": "2026-06-02"},
    })
    with pytest.raises(CompileError, match="拒绝编译"):
        compiler.compile(q, "duckdb")


def test_shared_dimension_filter_uses_fact_alias(compiler):
    query = MetricQuery.model_validate({
        "metrics": ["matches"],
        "group_by": ["match__game_mode"],
        "where": [{"dim": "match__game_mode", "op": "not_null"}],
    })
    sql = compiler.compile(query, "duckdb")
    assert "t.game_mode" in sql
    assert "NOT match.game_mode" not in sql


def test_distinct_measure_columns_are_qualified_after_dimension_join():
    compiler = MetricCompiler(load_domain("video"))
    query = MetricQuery.model_validate({"metrics": ["active_users"], "group_by": ["user__active_degree"]})
    sql = compiler.compile(query, "duckdb")
    assert "COUNT(DISTINCT t.user_id)" in sql


def test_retention_rejects_unsupported_constraints(compiler):
    q = MetricQuery.model_validate({
        "metrics": ["player_retention_d7"],
        "time": {"dimension": "player_match__dt", "grain": "day", "start": "2026-06-01", "end": "2026-06-02"},
        "where": [{"dim": "player_match__region", "op": "eq", "value": "CN"}],
    })
    with pytest.raises(CompileError, match="当前只支持 time"):
        compiler.compile(q, "duckdb")
