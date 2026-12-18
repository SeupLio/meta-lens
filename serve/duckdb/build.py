"""服务层（DuckDB）：把导出的 parquet 挂成 lake.<schema>.<table> 视图。

用法：
  python -m serve.duckdb.build            # 建/刷新 data/serving/serving.duckdb
  python -m serve.duckdb.build --add-mv   # 额外建物化视图（热点预聚合）
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))

import duckdb  # noqa: E402

from common import paths  # noqa: E402

SERVING = paths.DATA / "serving"


def build(db_path: pathlib.Path | None = None, add_mv: bool = False) -> pathlib.Path:
    db_path = db_path or (SERVING / "serving.duckdb")
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(db_path))
    con.execute("PRAGMA threads=16")
    con.execute("CREATE SCHEMA IF NOT EXISTS lake")
    manifest = {}
    for d in sorted(SERVING.iterdir()):
        if not d.is_dir() or "__" not in d.name:
            continue
        schema, table = d.name.split("__", 1)
        con.execute(f"CREATE SCHEMA IF NOT EXISTS lake.{schema}")
        glob = str(d / "*.parquet")
        con.execute(f"CREATE OR REPLACE VIEW lake.{schema}.{table} AS SELECT * FROM read_parquet('{glob}')")
        manifest[f"{schema}.{table}"] = str(glob)
    if add_mv:
        # 热点物化视图：视频日汇总（按 tag 预聚合），模拟 StarRocks 异步物化视图
        try:
            con.execute("CREATE SCHEMA IF NOT EXISTS lake.ads")
            con.execute("CREATE OR REPLACE TABLE lake.ads.tag_daily_mv AS SELECT * FROM lake.dws.tag_daily")
            manifest["ads.tag_daily_mv"] = "materialized"
        except Exception as e:  # noqa: BLE001
            manifest["ads.tag_daily_mv"] = f"failed: {e}"
    con.close()
    (SERVING / "views.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return db_path


def connect(read_only: bool = True):
    db = SERVING / "serving.duckdb"
    if not db.exists():
        build()
    return duckdb.connect(str(db), read_only=read_only)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--add-mv", action="store_true")
    a = ap.parse_args()
    p = build(add_mv=a.add_mv)
    con = duckdb.connect(str(p), read_only=True)
    tables = con.execute("SELECT table_schema, table_name FROM information_schema.tables "
                         "WHERE table_schema IN ('dwd','dws','dim','ads') ORDER BY 1,2").fetchall()
    print(json.dumps({"db": str(p), "tables": [f"{s}.{t}" for s, t in tables]}, ensure_ascii=False, indent=2))
    con.close()
