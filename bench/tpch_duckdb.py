"""TPC-H（DuckDB 内置扩展）基准：运行 22 条查询并核对参考答案。

用法：
    python -m bench.tpch_duckdb --sf 1 --out runs/tpch_duckdb.json

说明：
- 数据由 DuckDB tpch 扩展的 dbgen(sf) 现场生成，属于公开标准基准；
- 参考答案来自 tpch_answers(query_nr)；
- 数值按 1e-6 相对误差比较，字符串精确比较。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
import statistics
import time
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[1]


def _close(a, b) -> bool:
    if a == b:
        return True
    try:
        fa, fb = float(a), float(b)
    except (TypeError, ValueError):
        return str(a).strip() == str(b).strip()
    return math.isclose(fa, fb, rel_tol=1e-6, abs_tol=1e-6)


def _match(rows: list[tuple], answer: str) -> tuple[bool, str]:
    lines = [line for line in answer.strip().splitlines() if line.strip()]
    if not lines:
        return False, "empty answer"
    expected = [line.split("|") for line in lines[1:]]
    if len(rows) != len(expected):
        return False, f"row_count {len(rows)} != {len(expected)}"
    for i, (row, exp) in enumerate(zip(rows, expected)):
        if len(row) != len(exp):
            return False, f"row {i} column_count {len(row)} != {len(exp)}"
        for j, (got, want) in enumerate(zip(row, exp)):
            if not _close(got, want):
                return False, f"row {i} col {j}: {got!r} != {want!r}"
    return True, ""


def run(sf: float) -> dict:
    con = duckdb.connect()
    con.execute("INSTALL tpch")
    con.execute("LOAD tpch")
    t0 = time.perf_counter()
    con.execute(f"CALL dbgen(sf={sf})")
    gen_ms = (time.perf_counter() - t0) * 1000
    lineitem_rows = con.execute("SELECT count(*) FROM lineitem").fetchone()[0]
    queries = dict(con.execute("SELECT query_nr, query FROM tpch_queries() ORDER BY query_nr").fetchall())
    answers = dict(con.execute("SELECT query_nr, answer FROM tpch_answers() WHERE scale_factor = ?", [sf]).fetchall())

    results = []
    for nr in sorted(queries):
        started = time.perf_counter()
        try:
            rows = con.execute(queries[nr]).fetchall()
            elapsed_ms = (time.perf_counter() - started) * 1000
            matched, reason = _match(rows, answers.get(nr, ""))
            results.append({
                "query_nr": nr,
                "elapsed_ms": round(elapsed_ms, 2),
                "rows": len(rows),
                "answer_match": matched,
                "reason": reason,
            })
        except Exception as exc:  # noqa: BLE001
            results.append({
                "query_nr": nr,
                "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
                "rows": None,
                "answer_match": False,
                "reason": f"{type(exc).__name__}: {exc}",
            })
    times = [r["elapsed_ms"] for r in results if r["rows"] is not None]
    passed = [r for r in results if r["answer_match"]]
    return {
        "generated_at": dt.datetime.now(dt.UTC).isoformat(),
        "benchmark": "TPC-H",
        "engine": f"duckdb {duckdb.__version__}",
        "scale_factor": sf,
        "lineitem_rows": int(lineitem_rows),
        "query_count": len(results),
        "answers_matched": len(passed),
        "total_ms": round(sum(times), 2),
        "median_ms": round(statistics.median(times), 2) if times else None,
        "max_ms": round(max(times), 2) if times else None,
        "data_generation_ms": round(gen_ms, 2),
        "queries": results,
        "ok": len(passed) == len(results) and len(results) == 22,
        "env": {"cpu_count": os.cpu_count()},
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sf", type=float, default=1.0)
    ap.add_argument("--out", default="runs/tpch_duckdb.json")
    args = ap.parse_args()
    result = run(args.sf)
    out_path = Path(args.out)
    if not out_path.is_absolute():
        out_path = ROOT / out_path
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "out": str(out_path),
        "sf": result["scale_factor"],
        "lineitem_rows": result["lineitem_rows"],
        "answers_matched": result["answers_matched"],
        "query_count": result["query_count"],
        "total_ms": result["total_ms"],
        "ok": result["ok"],
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
