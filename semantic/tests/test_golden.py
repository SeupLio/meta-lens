"""黄金测试：编译器产出 SQL 与手写 SQL 的结果逐行一致（DuckDB）。

覆盖 50 个查询；期望值来自 golden/cases.py 的手写 SQL，绝不调用编译器生成期望值。
"""
from __future__ import annotations

import math
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3]))

from semantic.compiler import MetricCompiler  # noqa: E402
from semantic.loader import load_domain  # noqa: E402
from semantic.schema import MetricQuery  # noqa: E402
from semantic.tests.fixtures import dataset  # noqa: E402
from semantic.tests.golden.cases import CASES  # noqa: E402


@pytest.fixture(scope="module")
def con():
    c = dataset.build()
    yield c
    c.close()


@pytest.fixture(scope="module")
def compiler():
    return MetricCompiler(load_domain("game"))


def _norm(rows: list[dict]) -> list[tuple]:
    out = []
    for r in rows:
        vals = []
        for v in r.values():
            if isinstance(v, float):
                vals.append(round(v, 6))
            elif isinstance(v, (int, str)) or v is None:
                vals.append(v)
            else:  # date/datetime → str
                vals.append(str(v))
        out.append(tuple(vals))
    return sorted(out, key=lambda t: tuple(str(x) for x in t))


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_golden_duckdb(con, compiler, case):
    sql = compiler.compile(MetricQuery.model_validate(case["q"]), dialect="duckdb")
    got = con.execute(sql).fetchall()
    cols = [d[0] for d in con.description]
    got_rows = [dict(zip(cols, r, strict=False)) for r in got]
    cur = con.execute(case["sql"])
    exp_cols = [d[0] for d in cur.description]
    exp_rows = [dict(zip(exp_cols, r, strict=False)) for r in cur.fetchall()]

    # 列名一致（顺序也一致），值按集合比较
    assert list(got_rows[0].keys()) == list(exp_rows[0].keys()) if got_rows and exp_rows else True, \
        f"{case['name']}: 列名不一致 got={list(got_rows[0].keys()) if got_rows else []} " \
        f"exp={list(exp_rows[0].keys()) if exp_rows else []}"
    assert len(got_rows) == len(exp_rows), f"{case['name']}: 行数 {len(got_rows)} != {len(exp_rows)}"
    g, e = _norm(got_rows), _norm(exp_rows)
    for a, b in zip(g, e, strict=False):
        for x, y in zip(a, b, strict=False):
            if isinstance(x, float) and isinstance(y, float):
                assert math.isclose(x, y, rel_tol=1e-9, abs_tol=1e-9), f"{case['name']}: {a} != {b}"
            else:
                assert str(x) == str(y), f"{case['name']}: {a} != {b}"


def test_case_count():
    assert len(CASES) >= 50
