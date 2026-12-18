"""DWS 层（视频域）：视频×日、用户×日、标签×日 汇总宽表。

口径约定：所有比率都保留分子分母，不在汇总层提前相除（避免“对均值再平均”）。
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
from jobs.spark.common import ensure_db, reconcile  # noqa: E402

DDL_VIDEO_DAILY = """
CREATE TABLE IF NOT EXISTS lake.dws.video_daily (
  video_id BIGINT, dt DATE, author_id BIGINT, video_type INT, tag INT,
  impressions BIGINT, clicks BIGINT, plays BIGINT, long_views BIGINT,
  likes BIGINT, comments BIGINT, follows BIGINT, forwards BIGINT, hates BIGINT,
  play_time_ms BIGINT, duration_ms BIGINT, users BIGINT,
  ctr DOUBLE, long_view_rate DOUBLE
) USING iceberg PARTITIONED BY (dt)
TBLPROPERTIES ('write.target-file-size-bytes'='134217728')
"""

DDL_USER_DAILY = """
CREATE TABLE IF NOT EXISTS lake.dws.user_daily (
  user_id BIGINT, dt DATE, impressions BIGINT, clicks BIGINT, plays BIGINT, long_views BIGINT,
  watch_time_ms BIGINT, videos BIGINT, likes BIGINT, comments BIGINT, follows BIGINT, forwards BIGINT,
  avg_watch_ratio DOUBLE, active_degree STRING
) USING iceberg PARTITIONED BY (dt)
TBLPROPERTIES ('write.target-file-size-bytes'='67108864')
"""

DDL_TAG_DAILY = """
CREATE TABLE IF NOT EXISTS lake.dws.tag_daily (
  tag INT, dt DATE, impressions BIGINT, clicks BIGINT, plays BIGINT, long_views BIGINT,
  play_time_ms BIGINT, duration_ms BIGINT, videos BIGINT, ctr DOUBLE, long_view_rate DOUBLE
) USING iceberg PARTITIONED BY (dt)
TBLPROPERTIES ('write.target-file-size-bytes'='33554432')
"""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=0)
    a = ap.parse_args()

    spark = get_spark("dws-video", extra={"spark.sql.codegen.wholeStage": "false",
                                          "spark.sql.codegen.factoryMode": "NO_CODEGEN"})
    ensure_db(spark, "dws")
    t0 = time.time()
    dwd = spark.table("lake.dwd.video_impression")
    if a.days:
        max_dt = spark.sql("SELECT MAX(dt) m FROM lake.dwd.video_impression").collect()[0]["m"]
        dwd = dwd.where(f"dt >= date_sub(DATE '{max_dt}', {a.days})")
    dwd.createOrReplaceTempView("dwd")

    spark.sql(DDL_VIDEO_DAILY)
    spark.sql("""
        INSERT OVERWRITE lake.dws.video_daily
        SELECT video_id, dt, MAX(author_id) AS author_id, MAX(video_type) AS video_type, MAX(tag) AS tag,
               COUNT(*) AS impressions,
               SUM(CASE WHEN is_click THEN 1 ELSE 0 END) AS clicks,
               SUM(CASE WHEN play_time_ms > 0 THEN 1 ELSE 0 END) AS plays,
               SUM(CASE WHEN long_view THEN 1 ELSE 0 END) AS long_views,
               SUM(CASE WHEN is_like THEN 1 ELSE 0 END) AS likes,
               SUM(CASE WHEN is_comment THEN 1 ELSE 0 END) AS comments,
               SUM(CASE WHEN is_follow THEN 1 ELSE 0 END) AS follows,
               SUM(CASE WHEN is_forward THEN 1 ELSE 0 END) AS forwards,
               SUM(CASE WHEN is_hate THEN 1 ELSE 0 END) AS hates,
               SUM(play_time_ms) AS play_time_ms, SUM(duration_ms) AS duration_ms,
               COUNT(DISTINCT user_id) AS users,
               SUM(CASE WHEN is_click THEN 1 ELSE 0 END) * 1.0 / COUNT(*) AS ctr,
               SUM(CASE WHEN long_view THEN 1 ELSE 0 END) * 1.0 /
                   NULLIF(SUM(CASE WHEN play_time_ms > 0 THEN 1 ELSE 0 END), 0) AS long_view_rate
        FROM dwd GROUP BY video_id, dt
    """)

    spark.sql(DDL_USER_DAILY)
    spark.sql("""
        INSERT OVERWRITE lake.dws.user_daily
        SELECT user_id, dt,
               COUNT(*) AS impressions,
               SUM(CASE WHEN is_click THEN 1 ELSE 0 END) AS clicks,
               SUM(CASE WHEN play_time_ms > 0 THEN 1 ELSE 0 END) AS plays,
               SUM(CASE WHEN long_view THEN 1 ELSE 0 END) AS long_views,
               SUM(play_time_ms) AS watch_time_ms,
               COUNT(DISTINCT video_id) AS videos,
               SUM(CASE WHEN is_like THEN 1 ELSE 0 END) AS likes,
               SUM(CASE WHEN is_comment THEN 1 ELSE 0 END) AS comments,
               SUM(CASE WHEN is_follow THEN 1 ELSE 0 END) AS follows,
               SUM(CASE WHEN is_forward THEN 1 ELSE 0 END) AS forwards,
               AVG(watch_ratio) AS avg_watch_ratio,
               MAX(user_active_degree) AS active_degree
        FROM dwd GROUP BY user_id, dt
    """)

    spark.sql(DDL_TAG_DAILY)
    spark.sql("""
        INSERT OVERWRITE lake.dws.tag_daily
        SELECT tag, dt,
               COUNT(*) AS impressions,
               SUM(CASE WHEN is_click THEN 1 ELSE 0 END) AS clicks,
               SUM(CASE WHEN play_time_ms > 0 THEN 1 ELSE 0 END) AS plays,
               SUM(CASE WHEN long_view THEN 1 ELSE 0 END) AS long_views,
               SUM(play_time_ms) AS play_time_ms, SUM(duration_ms) AS duration_ms,
               COUNT(DISTINCT video_id) AS videos,
               SUM(CASE WHEN is_click THEN 1 ELSE 0 END) * 1.0 / COUNT(*) AS ctr,
               SUM(CASE WHEN long_view THEN 1 ELSE 0 END) * 1.0 /
                   NULLIF(SUM(CASE WHEN play_time_ms > 0 THEN 1 ELSE 0 END), 0) AS long_view_rate
        FROM dwd GROUP BY tag, dt
    """)

    rec = reconcile(spark, [
        ("dwd_to_video_daily",
         "SELECT COUNT(*) FROM lake.dwd.video_impression",
         "SELECT COALESCE(SUM(impressions), 0) FROM lake.dws.video_daily"),
        ("dwd_to_user_daily",
         "SELECT COUNT(*) FROM lake.dwd.video_impression",
         "SELECT COALESCE(SUM(impressions), 0) FROM lake.dws.user_daily"),
        ("dwd_to_tag_daily",
         "SELECT COUNT(*) FROM lake.dwd.video_impression",
         "SELECT COALESCE(SUM(impressions), 0) FROM lake.dws.tag_daily"),
    ], paths.REPORTS / "dws_video_reconcile.json")

    stats = {"video_daily": spark.table("lake.dws.video_daily").count(),
             "user_daily": spark.table("lake.dws.user_daily").count(),
             "tag_daily": spark.table("lake.dws.tag_daily").count(),
             "elapsed_s": round(time.time() - t0, 1), "reconcile": rec}
    (paths.REPORTS / "dws_video.json").write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(stats, ensure_ascii=False))
    stop_spark(spark)
    return 0 if rec.get("_all_ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
