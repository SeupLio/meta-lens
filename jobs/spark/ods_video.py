"""ODS 层（视频域）：KuaiRand-27K parquet → Iceberg 落地表（按天分区）。

原始字段全是字符串（HF 上的 parquet 如此），ODS 只做类型收敛，不做业务变换；
`--sample-fraction` 用于 L1 的 1% 抽样（固定种子，可复现）。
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
from jobs.spark.common import ensure_db, write_partitioned  # noqa: E402

SRC = paths.RAW / "kuairand" / "27k_events_train_0000.parquet"

DDL = """
CREATE TABLE IF NOT EXISTS lake.ods.kuairand_log_raw (
  user_id BIGINT, video_id BIGINT, dt DATE, event_ts TIMESTAMP, hour INT,
  is_click BOOLEAN, is_like BOOLEAN, is_follow BOOLEAN, is_comment BOOLEAN, is_forward BOOLEAN,
  is_hate BOOLEAN, long_view BOOLEAN, play_time_ms BIGINT, duration_ms BIGINT,
  is_profile_enter BOOLEAN, is_rand BOOLEAN, tab INT, subset STRING
) USING iceberg PARTITIONED BY (dt)
TBLPROPERTIES ('write.target-file-size-bytes'='268435456', 'write.distribution-mode'='hash')
"""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sample-fraction", type=float, default=1.0)
    ap.add_argument("--seed", type=int, default=42)
    a = ap.parse_args()

    spark = get_spark("ods-video")
    ensure_db(spark, "ods")
    t0 = time.time()
    from pyspark.sql import functions as F

    df = spark.read.parquet(str(SRC))
    if a.sample_fraction < 1.0:
        df = df.sample(withReplacement=False, fraction=a.sample_fraction, seed=a.seed)

    def b(c):
        return F.when(F.col(c).isin("1", "True", "true"), True).otherwise(False).cast("boolean")

    out = (df.select(
        F.col("user_id").cast("bigint"),
        F.col("video_id").cast("bigint"),
        F.to_date(F.col("date"), "yyyyMMdd").alias("dt"),
        F.to_timestamp(F.col("time_ms").cast("double") / 1000).alias("event_ts"),
        (F.col("hourmin").cast("int") / 100).cast("int").alias("hour"),
        b("is_click").alias("is_click"), b("is_like").alias("is_like"), b("is_follow").alias("is_follow"),
        b("is_comment").alias("is_comment"), b("is_forward").alias("is_forward"), b("is_hate").alias("is_hate"),
        b("long_view").alias("long_view"),
        F.col("play_time_ms").cast("bigint"), F.col("duration_ms").cast("bigint"),
        b("is_profile_enter").alias("is_profile_enter"), b("is_rand").alias("is_rand"),
        F.col("tab").cast("int"), F.col("subset"))
        .where("user_id IS NOT NULL AND video_id IS NOT NULL AND dt IS NOT NULL")
        .repartition(64, "dt"))

    spark.sql(DDL)
    write_partitioned(out, "lake.ods.kuairand_log_raw")

    n = spark.table("lake.ods.kuairand_log_raw").count()
    stats = {"rows": n, "sample_fraction": a.sample_fraction, "seed": a.seed,
             "days": spark.sql("SELECT COUNT(DISTINCT dt) c FROM lake.ods.kuairand_log_raw").collect()[0]["c"],
             "elapsed_s": round(time.time() - t0, 1)}
    (paths.REPORTS / "ods_video.json").write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(stats, ensure_ascii=False))
    stop_spark(spark)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
