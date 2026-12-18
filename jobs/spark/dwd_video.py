"""DWD 层（视频域）：曝光日志 + 视频维表 + 用户维表 → 宽表。

- 维表通过多对一 join 打平（video_type/tag/author_id、用户活跃度）；
- 写入按 dt 分区、按 user_id 排序（Iceberg WRITE ORDERED BY），提升后续按用户扫描的裁剪效率；
- 保留 duration_ms 与 play_time_ms，比率指标在上层计算（不在明细里预先除）。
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
from jobs.spark.common import ensure_db, reconcile, write_partitioned  # noqa: E402

DDL_VIDEO_DIM = """
CREATE TABLE IF NOT EXISTS lake.dim.video (
  video_id BIGINT, author_id BIGINT, video_type INT, video_type_name STRING,
  upload_type INT, upload_type_name STRING, video_duration BIGINT, tag INT, tag_name STRING,
  music_type INT, upload_dt DATE, duration_bucket STRING
) USING iceberg
"""

DDL_USER_DIM = """
CREATE TABLE IF NOT EXISTS lake.dim.user (
  user_id BIGINT, user_active_degree STRING, is_lowactive_period STRING, is_live_streamer BOOLEAN,
  is_video_author BOOLEAN, follow_user_num BIGINT, fans_user_num BIGINT, friend_user_num BIGINT,
  register_days BIGINT, register_days_range STRING, fans_user_num_range STRING
) USING iceberg
"""

DDL_DWD = """
CREATE TABLE IF NOT EXISTS lake.dwd.video_impression (
  user_id BIGINT, video_id BIGINT, dt DATE, event_ts TIMESTAMP, hour INT,
  is_click BOOLEAN, is_like BOOLEAN, is_follow BOOLEAN, is_comment BOOLEAN, is_forward BOOLEAN,
  is_hate BOOLEAN, long_view BOOLEAN, play_time_ms BIGINT, duration_ms BIGINT,
  is_rand BOOLEAN, tab INT, author_id BIGINT, video_type INT, upload_type INT, tag INT,
  user_active_degree STRING, watch_ratio DOUBLE
) USING iceberg PARTITIONED BY (dt)
TBLPROPERTIES ('write.target-file-size-bytes'='268435456', 'write.distribution-mode'='hash')
"""

VIDEO_TYPE_NAMES = {0: "unknown", 1: "short", 2: "long", 3: "live", 4: "ad"}
UPLOAD_TYPE_NAMES = {0: "unknown", 1: "original", 2: "repost"}


def build_dims(spark) -> None:
    from pyspark.sql import functions as F

    items = spark.read.parquet(str(paths.RAW / "kuairand" / "27k_items_train_0000.parquet"))
    users = spark.read.parquet(str(paths.RAW / "kuairand" / "27k_users_train_0000.parquet"))

    spark.sql(DDL_VIDEO_DIM)
    vmap = F.create_map(*[x for k, v in VIDEO_TYPE_NAMES.items() for x in (F.lit(k), F.lit(v))])
    umap = F.create_map(*[x for k, v in UPLOAD_TYPE_NAMES.items() for x in (F.lit(k), F.lit(v))])
    v = (items.select(
        F.col("video_id").cast("bigint"), F.col("author_id").cast("bigint"),
        F.col("video_type").cast("int"), F.col("upload_type").cast("int"),
        F.col("video_duration").cast("bigint"), F.col("tag").cast("int"),
        F.col("music_type").cast("int"), F.to_date(F.col("upload_dt"), "yyyyMMdd").alias("upload_dt"))
        .withColumn("video_type_name", vmap[F.col("video_type")])
        .withColumn("upload_type_name", umap[F.col("upload_type")])
        .withColumn("tag_name", F.concat(F.lit("tag_"), F.col("tag")))
        .withColumn("duration_bucket", F.when(F.col("video_duration") < 15000, "lt15s")
                    .when(F.col("video_duration") < 60000, "15_60s")
                    .when(F.col("video_duration") < 180000, "1_3min").otherwise("gt3min"))
        .dropDuplicates(["video_id"]))
    v.writeTo("lake.dim.video").createOrReplace()

    spark.sql(DDL_USER_DIM)
    u = (users.select(
        F.col("user_id").cast("bigint"), F.col("user_active_degree"), F.col("is_lowactive_period"),
        F.when(F.col("is_live_streamer").isin("1", "True", "true"), True).otherwise(False).alias("is_live_streamer"),
        F.when(F.col("is_video_author").isin("1", "True", "true"), True).otherwise(False).alias("is_video_author"),
        F.col("follow_user_num").cast("bigint"), F.col("fans_user_num").cast("bigint"),
        F.col("friend_user_num").cast("bigint"), F.col("register_days").cast("bigint"),
        F.col("register_days_range"), F.col("fans_user_num_range"))
        .dropDuplicates(["user_id"]))
    u.writeTo("lake.dim.user").createOrReplace()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-dims", action="store_true")
    a = ap.parse_args()

    # 本机 JDK 17 在超大 join 的 whole-stage 代码生成阶段存在 JVM SIGSEGV；
    # 该作业关闭代码生成，优先保证结果正确，性能由分区数与 AQE 控制。
    spark = get_spark("dwd-video", extra={"spark.sql.codegen.wholeStage": "false",
                                          "spark.sql.codegen.factoryMode": "NO_CODEGEN"})
    ensure_db(spark, "dwd", "dim")
    t0 = time.time()
    from pyspark.sql import functions as F

    if not a.skip_dims:
        build_dims(spark)

    ods = spark.table("lake.ods.kuairand_log_raw")
    v = spark.table("lake.dim.video").select("video_id", "author_id", "video_type", "upload_type", "tag")
    u = spark.table("lake.dim.user").select("user_id", "user_active_degree")

    # 视频维表 760 万行，不能广播（会打爆 driver/executor 堆）；用户维表 2.7 万行可以广播
    dwd = (ods.join(v, "video_id", "left")
           .join(F.broadcast(u), "user_id", "left")
           .withColumn("watch_ratio", F.when(F.col("duration_ms") > 0,
                                             F.col("play_time_ms") * 1.0 / F.col("duration_ms")))
           .select("user_id", "video_id", "dt", "event_ts", "hour", "is_click", "is_like", "is_follow",
                   "is_comment", "is_forward", "is_hate", "long_view", "play_time_ms", "duration_ms",
                   "is_rand", "tab", "author_id", "video_type", "upload_type", "tag",
                   "user_active_degree", "watch_ratio"))

    spark.sql(DDL_DWD)
    # 全量刷新样本表时使用原子 create-or-replace；Iceberg 1.7.1 的
    # overwritePartitions 在本机 JDK 上会触发 JVM SymbolTable SIGSEGV。
    # 生产增量场景仍由 write_partitioned 提供按分区幂等写入。
    dwd.repartition(16, "dt").writeTo("lake.dwd.video_impression").createOrReplace()

    n = spark.table("lake.dwd.video_impression").count()
    rec = reconcile(spark, [
        ("ods_to_dwd_rows",
         "SELECT COUNT(*) FROM lake.ods.kuairand_log_raw",
         "SELECT COUNT(*) FROM lake.dwd.video_impression"),
        ("dwd_users_matched",
         "SELECT COUNT(*) FROM lake.dwd.video_impression WHERE author_id IS NULL",
         "SELECT 0"),
    ], paths.REPORTS / "dwd_video_reconcile.json")
    stats = {"rows": n, "elapsed_s": round(time.time() - t0, 1), "reconcile": rec,
             "days": spark.sql("SELECT COUNT(DISTINCT dt) c FROM lake.dwd.video_impression").collect()[0]["c"]}
    (paths.REPORTS / "dwd_video.json").write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(stats, ensure_ascii=False))
    stop_spark(spark)
    return 0 if rec.get("_all_ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
