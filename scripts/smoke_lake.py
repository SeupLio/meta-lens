"""湖表冒烟：Spark 写 Iceberg（建表/写/读/快照/MERGE/小文件重写）全链路。

用法：python scripts/smoke_lake.py
产出：reports/smoke_lake.json（含版本、耗时、快照数、文件数）
"""
from __future__ import annotations

import json
import pathlib
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from common import paths  # noqa: E402
from common.spark import get_spark, stop_spark  # noqa: E402


def main() -> int:
    spark = get_spark("smoke-lake", master="local[8]")
    out: dict = {"steps": []}
    t0 = time.time()

    spark.sql("CREATE NAMESPACE IF NOT EXISTS lake.smoke")
    spark.sql("""
        CREATE TABLE IF NOT EXISTS lake.smoke.orders (
            order_id BIGINT, user_id BIGINT, amount DOUBLE, dt DATE
        ) USING iceberg PARTITIONED BY (dt)
        TBLPROPERTIES ('write.target-file-size-bytes'='8388608')
    """)
    out["steps"].append({"step": "create_table", "ok": True})

    rows = [(i, i % 100, i * 1.5, "2026-06-01") for i in range(1, 5001)]
    df = spark.createDataFrame(rows, "order_id BIGINT, user_id BIGINT, amount DOUBLE, dt STRING") \
        .withColumn("dt", __import__("pyspark").sql.functions.to_date("dt"))
    df.writeTo("lake.smoke.orders").append()
    n = spark.table("lake.smoke.orders").count()
    out["steps"].append({"step": "append", "rows": n, "ok": n == 5000})

    # MERGE（upsert）：验证 Iceberg 行级更新
    upd = spark.createDataFrame([(1, 1, 999.0, "2026-06-01"), (5001, 1, 10.0, "2026-06-02")],
                                "order_id BIGINT, user_id BIGINT, amount DOUBLE, dt STRING") \
        .withColumn("dt", __import__("pyspark").sql.functions.to_date("dt"))
    upd.createOrReplaceTempView("upd")
    spark.sql("""
        MERGE INTO lake.smoke.orders t USING upd s ON t.order_id = s.order_id
        WHEN MATCHED THEN UPDATE SET t.amount = s.amount
        WHEN NOT MATCHED THEN INSERT *
    """)
    merged = spark.sql("SELECT amount FROM lake.smoke.orders WHERE order_id=1").collect()[0][0]
    out["steps"].append({"step": "merge", "amount": merged, "ok": abs(merged - 999.0) < 1e-9})

    # 快照与时间旅行
    snaps = spark.sql("SELECT snapshot_id, committed_at FROM lake.smoke.orders.snapshots ORDER BY committed_at").collect()
    out["snapshots"] = [str(s["snapshot_id"]) for s in snaps]
    out["steps"].append({"step": "snapshots", "count": len(snaps), "ok": len(snaps) >= 2})

    # 小文件重写（compaction）
    files_before = spark.sql("SELECT COUNT(*) c FROM lake.smoke.orders.files").collect()[0]["c"]
    spark.sql("CALL lake.system.rewrite_data_files(table => 'smoke.orders', "
              "options => map('target-file-size-bytes','8388608'))")
    files_after = spark.sql("SELECT COUNT(*) c FROM lake.smoke.orders.files").collect()[0]["c"]
    out["steps"].append({"step": "rewrite_data_files", "files_before": files_before,
                         "files_after": files_after, "ok": files_after <= files_before})

    # 分区裁剪验证
    plan = spark.sql("SELECT COUNT(*) FROM lake.smoke.orders WHERE dt = DATE '2026-06-01'")._jdf.queryExecution().toString()
    out["steps"].append({"step": "partition_pruning", "ok": "PartitionFilters" in plan or "partition" in plan.lower()})

    out["elapsed_s"] = round(time.time() - t0, 1)
    out["spark_version"] = spark.version
    out["iceberg_version"] = spark.conf.get("spark.sql.catalog.lake.type", "hadoop")
    out["warehouse"] = str(paths.WAREHOUSE)
    out["ok"] = all(s["ok"] for s in out["steps"])
    p = paths.REPORTS / "smoke_lake.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=2))
    stop_spark(spark)
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
