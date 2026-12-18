"""把湖表导出为 parquet「服务层」快照，供 DuckDB 直接查询（替代 StarRocks 的只读服务层）。

背景：本机无 docker/root，无法起 StarRocks（见 docs/decisions/0002-no-docker.md）。
服务层选 DuckDB：单文件、列存、支持 parquet 直接扫描与视图，交互查询毫秒级；
语义层的 `starrocks` 方言 SQL 与 `duckdb` 方言高度兼容，切换成本低。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from common import paths  # noqa: E402
from common.spark import get_spark, stop_spark  # noqa: E402

TABLES = [
    "dim.hero", "dim.patch", "dim.region_map", "dim.video", "dim.user",
    "dwd.dota_player_match", "dwd.dota_match", "dwd.video_impression",
    "dws.hero_daily", "dws.player_daily", "dws.region_daily",
    "dws.video_daily", "dws.user_daily", "dws.tag_daily",
]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tables", default="", help="逗号分隔；默认全部")
    ap.add_argument("--out", default=str(paths.DATA / "serving"))
    a = ap.parse_args()

    spark = get_spark("export-serving", extra={"spark.sql.codegen.wholeStage": "false",
                                               "spark.sql.codegen.factoryMode": "NO_CODEGEN"})
    out_root = Path(a.out)
    out_root.mkdir(parents=True, exist_ok=True)
    wanted = [t.strip() for t in a.tables.split(",") if t.strip()] or TABLES
    stats = {}
    t0 = time.time()
    for t in wanted:
        full = f"lake.{t}"
        try:
            df = spark.table(full)
        except Exception as e:  # noqa: BLE001
            stats[t] = {"skipped": str(e)[:120]}
            continue
        dest = out_root / t.replace(".", "__")
        (df.repartition(8) if "dwd.video" not in t else df.repartition(64)).write \
            .mode("overwrite").parquet(str(dest))
        stats[t] = {"rows": spark.table(full).count(), "path": str(dest)}
        print(f"[export] {full} -> {dest} rows={stats[t]['rows']}", flush=True)
    stats["_elapsed_s"] = round(time.time() - t0, 1)
    (out_root / "manifest.json").write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(stats, ensure_ascii=False))
    stop_spark(spark)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
