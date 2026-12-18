"""扇出陷阱测试：编译器必须保证“先聚合后连接”，并拒绝一对多维度。"""
from __future__ import annotations

import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3]))

from semantic.compiler import CompileError, MetricCompiler  # noqa: E402
from semantic.loader import load_domain  # noqa: E402
from semantic.schema import MetricQuery  # noqa: E402
from semantic.tests.fixtures import dataset  # noqa: E402


@pytest.fixture(scope="module")
def con():
    c = dataset.build()
    yield c
    c.close()


@pytest.fixture(scope="module")
def compiler():
    return MetricCompiler(load_domain("game"))


def test_cross_model_metrics_are_not_inflated(con, compiler):
    """picks（玩家明细，40 行）与 match_count（对局表，4 行）同时按 dt 输出：
    若先 JOIN 再聚合，picks 会被放大 10 倍。正确结果 day1=20, day2=20。"""
    q = MetricQuery.model_validate({"metrics": ["picks", "match_count"], "group_by": ["player_match__dt"]})
    rows = {str(r[0]): (r[1], r[2]) for r in con.execute(compiler.compile(q, "duckdb")).fetchall()}
    assert rows["2026-06-01"] == (20, 2), rows
    assert rows["2026-06-02"] == (20, 2), rows


def test_three_models_in_one_query(con, compiler):
    """player_match + hero + patch 三个模型同时出现：picks 按英雄主属性与版本分组。"""
    q = MetricQuery.model_validate({
        "metrics": ["picks"],
        "group_by": ["hero__primary_attr", "patch__patch_name"],
        "time": {"dimension": "player_match__dt", "grain": "day", "start": "2026-06-01", "end": "2026-06-02"},
    })
    rows = con.execute(compiler.compile(q, "duckdb")).fetchall()
    assert rows, "应当有结果"
    total = sum(r[-1] for r in rows)
    assert total == 40, f"picks 总数应为 40，实际 {total}"


def test_match_metric_cannot_group_by_hero(compiler):
    """对局级指标按英雄维度分组 = 一场对局对应多个英雄 → 必须拒绝（扇出）。"""
    q = MetricQuery.model_validate({"metrics": ["match_count"], "group_by": ["hero__primary_attr"]})
    with pytest.raises(CompileError) as ei:
        compiler.compile(q, "duckdb")
    assert "扇出" in str(ei.value)


def test_one_to_many_dimension_is_rejected(compiler):
    """从 match 模型出发按 player_match 的 hero_id 分组 → 一对多 → 拒绝编译。"""
    q = MetricQuery.model_validate({"metrics": ["match_count"], "group_by": ["player_match__hero_id"]})
    with pytest.raises(CompileError) as ei:
        compiler.compile(q, "duckdb")
    assert "扇出" in str(ei.value)


def test_unknown_dimension_rejected(compiler):
    with pytest.raises((KeyError, CompileError)):
        compiler.compile(MetricQuery.model_validate({"metrics": ["picks"], "group_by": ["hero__nope"]}), "duckdb")


def test_ratio_denominator_zero_returns_null(con, compiler):
    """分母为 0 时应为 NULL 而不是抛错/除零。"""
    q = MetricQuery.model_validate({"metrics": ["kda"],
                                    "where": [{"dim": "player_match__hero_id", "op": "eq", "value": 999}]})
    rows = con.execute(compiler.compile(q, "duckdb")).fetchall()
    assert rows[0][0] is None
