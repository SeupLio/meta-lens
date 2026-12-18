"""ODS 层：OpenDota Explorer JSONL → Iceberg 原始表。

- 保留整行 JSON（payload），只额外解析出 match_id / dt 两个分区与连接键；
- 分区 dt 取自对局开始时间（事件时间），保证重放与迟到数据可控；
- 写入前按 (match_id, account_id) 去重：Explorer 分页边界可能重叠。
"""
from __future__ import annotations

import argparse
import glob
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from common import paths  # noqa: E402
from common.spark import get_spark, stop_spark  # noqa: E402
from jobs.spark.common import ensure_db, write_partitioned  # noqa: E402

DDL_PLAYER = """
CREATE TABLE IF NOT EXISTS lake.ods.dota_player_match_raw (
  match_id BIGINT, account_id BIGINT, dt DATE, payload STRING, ingested_at TIMESTAMP
) USING iceberg PARTITIONED BY (dt)
TBLPROPERTIES ('write.target-file-size-bytes'='134217728', 'write.distribution-mode'='hash')
"""

DDL_MATCH = """
CREATE TABLE IF NOT EXISTS lake.ods.dota_match_raw (
  match_id BIGINT, dt DATE, payload STRING, ingested_at TIMESTAMP
) USING iceberg PARTITIONED BY (dt)
TBLPROPERTIES ('write.target-file-size-bytes'='134217728')
"""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", default="player_matches", choices=["player_matches", "matches_meta"])
    ap.add_argument("--limit-files", type=int, default=0)
    a = ap.parse_args()

    spark = get_spark(f"ods-dota-{a.dataset}")
    ensure_db(spark, "ods")
    t0 = time.time()

    files = sorted(glob.glob(str(paths.RAW / "opendota" / "explorer" / a.dataset / "dt=*" / "*.jsonl")))
    if a.limit_files:
        files = files[: a.limit_files]
    if not files:
        print("没有输入文件，请先运行 ingest.opendota.cli explorer")
        return 1

    df = spark.read.text(files).selectExpr("value AS payload")
    if a.dataset == "player_matches":
        spark.sql(DDL_PLAYER)
        from pyspark.sql import functions as F

        parsed = (df.select("payload",
                            F.from_json("payload", "match_id BIGINT, account_id BIGINT, start_time BIGINT").alias("j"))
                  .select("j.match_id", "j.account_id",
                          F.to_date(F.from_unixtime("j.start_time")).alias("dt"), "payload")
                  .withColumn("ingested_at", F.current_timestamp()))
        parsed = parsed.repartition(24).dropDuplicates(["match_id", "account_id"]).repartition(16, "dt")
        write_partitioned(parsed, "lake.ods.dota_player_match_raw")
        n = spark.table("lake.ods.dota_player_match_raw").count()
    else:
        spark.sql(DDL_MATCH)
        from pyspark.sql import functions as F

        parsed = (df.select("payload", F.from_json("payload", "match_id BIGINT, start_time BIGINT").alias("j"))
                  .select("j.match_id", F.to_date(F.from_unixtime("j.start_time")).alias("dt"), "payload")
                  .withColumn("ingested_at", F.current_timestamp()))
        parsed = parsed.repartition(8).dropDuplicates(["match_id"]).repartition(8, "dt")
        write_partitioned(parsed, "lake.ods.dota_match_raw")
        n = spark.table("lake.ods.dota_match_raw").count()

    stats = {"dataset": a.dataset, "rows": n, "elapsed_s": round(time.time() - t0, 1),
             "partitions": spark.sql(f"SELECT COUNT(DISTINCT dt) c FROM lake.ods."
                                     f"{'dota_player_match_raw' if a.dataset=='player_matches' else 'dota_match_raw'}"
                                     ).collect()[0]["c"]}
    print(json.dumps(stats, ensure_ascii=False))
    (paths.REPORTS / f"ods_{a.dataset}.json").write_text(json.dumps(stats, ensure_ascii=False, indent=2),
                                                         encoding="utf-8")
    stop_spark(spark)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
