"""count_distinct 不可加：在预聚合表上请求更粗粒度时必须拒绝编译。

这是语义层最容易出错的地方之一：
  dws 表里每天一个用户的 DAU 是 1000，一周 7 天加起来不是 7000（同一个人会被重复计数）。
编译器只能对「明细模型」做任意粒度的 count_distinct；对「汇总模型」必须校验粒度。
"""
from __future__ import annotations

import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3]))

from semantic.compiler import CompileError, MetricCompiler  # noqa: E402
from semantic.loader import load_graph  # noqa: E402
from semantic.schema import MetricQuery  # noqa: E402

YAML = """
domain: test_nonadditive
semantic_models:
  - name: user_daily
    table: lake.dws.user_daily_test
    grain: day
    entities:
      - {name: user, type: foreign, expr: user_id}
    dimensions:
      - {name: dt, type: time, expr: dt, grains: [day, week, month]}
    measures:
      - {name: dau_sum, agg: sum, expr: dau, description: 预聚合的日活}
      - {name: users, agg: count_distinct, expr: user_id}
metrics:
  - {name: dau_from_dws, type: simple, measure: user_daily.dau_sum, owner: test}
  - {name: distinct_users_dws, type: simple, measure: user_daily.users, owner: test}
"""


@pytest.fixture()
def compiler(tmp_path):
    p = tmp_path / "t.yml"
    p.write_text(YAML, encoding="utf-8")
    return MetricCompiler(load_graph(p))


def test_count_distinct_rejected_at_coarser_grain(compiler):
    q = MetricQuery.model_validate({
        "metrics": ["distinct_users_dws"],
        "time": {"dimension": "user_daily__dt", "grain": "week", "start": "2026-06-01", "end": "2026-06-30"},
    })
    with pytest.raises(CompileError) as ei:
        compiler.compile(q, "duckdb")
    assert "count_distinct" in str(ei.value)


def test_count_distinct_allowed_at_native_grain(compiler):
    q = MetricQuery.model_validate({
        "metrics": ["distinct_users_dws"],
        "time": {"dimension": "user_daily__dt", "grain": "day", "start": "2026-06-01", "end": "2026-06-30"},
    })
    sql = compiler.compile(q, "duckdb")
    assert "COUNT(DISTINCT" in sql.upper()


def test_additive_measure_allowed_at_coarser_grain(compiler):
    q = MetricQuery.model_validate({
        "metrics": ["dau_from_dws"],
        "time": {"dimension": "user_daily__dt", "grain": "month", "start": "2026-06-01", "end": "2026-06-30"},
    })
    assert "SUM" in compiler.compile(q, "duckdb").upper()
