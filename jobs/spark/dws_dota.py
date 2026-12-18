"""DWS 层（游戏域）：从 DWD 明细汇总宽表。

- dws.hero_daily   ：英雄 × 日 × 大区 × 版本（胜率分析、版本因果分析的主表）
- dws.player_daily ：玩家 × 日（留存、分群、流失预测的输入）
- dws.region_daily ：大区 × 日（大盘监控）
所有汇总都保留「分子/分母」原始计数，避免下游再算比率时出现口径漂移。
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

DDL_HERO_DAILY = """
CREATE TABLE IF NOT EXISTS lake.dws.hero_daily (
  hero_id INT, dt DATE, region STRING, patch_key STRING,
  picks BIGINT, wins BIGINT, kills BIGINT, deaths BIGINT, assists BIGINT,
  duration_s BIGINT, gpm_sum BIGINT, xpm_sum BIGINT, players BIGINT,
  avg_gpm DOUBLE, avg_xpm DOUBLE, win_rate DOUBLE
) USING iceberg PARTITIONED BY (dt)
TBLPROPERTIES ('write.target-file-size-bytes'='67108864')
"""

DDL_PLAYER_DAILY = """
CREATE TABLE IF NOT EXISTS lake.dws.player_daily (
  account_id BIGINT, dt DATE, matches BIGINT, wins BIGINT, kills BIGINT, deaths BIGINT, assists BIGINT,
  gpm_sum BIGINT, xpm_sum BIGINT, heroes BIGINT, avg_party_size DOUBLE,
  first_match_ts TIMESTAMP, last_match_ts TIMESTAMP, play_minutes DOUBLE
) USING iceberg PARTITIONED BY (dt)
TBLPROPERTIES ('write.target-file-size-bytes'='67108864')
"""

DDL_REGION_DAILY = """
CREATE TABLE IF NOT EXISTS lake.dws.region_daily (
  region STRING, dt DATE, matches BIGINT, players BIGINT, picks BIGINT, wins BIGINT, win_rate DOUBLE,
  avg_duration_min DOUBLE
) USING iceberg PARTITIONED BY (dt)
TBLPROPERTIES ('write.target-file-size-bytes'='33554432')
"""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=0)
    a = ap.parse_args()

    spark = get_spark("dws-dota")
    ensure_db(spark, "dws")
    t0 = time.time()
    pm = spark.table("lake.dwd.dota_player_match")
    if a.days:
        max_dt = spark.sql("SELECT MAX(dt) m FROM lake.dwd.dota_player_match").collect()[0]["m"]
        pm = pm.where(f"dt >= date_sub(DATE '{max_dt}', {a.days})")
    pm.createOrReplaceTempView("pm")

    spark.sql(DDL_HERO_DAILY)
    spark.sql("""
        INSERT OVERWRITE lake.dws.hero_daily
        SELECT hero_id, dt, region, patch_key,
               COUNT(*) AS picks,
               SUM(CASE WHEN win THEN 1 ELSE 0 END) AS wins,
               SUM(kills) AS kills, SUM(deaths) AS deaths, SUM(assists) AS assists,
               SUM(duration_s) AS duration_s,
               SUM(gold_per_min) AS gpm_sum, SUM(xp_per_min) AS xpm_sum,
               COUNT(DISTINCT account_id) AS players,
               AVG(gold_per_min) AS avg_gpm, AVG(xp_per_min) AS avg_xpm,
               SUM(CASE WHEN win THEN 1 ELSE 0 END) * 1.0 / COUNT(*) AS win_rate
        FROM pm GROUP BY hero_id, dt, region, patch_key
    """)

    spark.sql(DDL_PLAYER_DAILY)
    spark.sql("""
        INSERT OVERWRITE lake.dws.player_daily
        SELECT account_id, dt,
               COUNT(DISTINCT match_id) AS matches,
               SUM(CASE WHEN win THEN 1 ELSE 0 END) AS wins,
               SUM(kills) AS kills, SUM(deaths) AS deaths, SUM(assists) AS assists,
               SUM(gold_per_min) AS gpm_sum, SUM(xp_per_min) AS xpm_sum,
               COUNT(DISTINCT hero_id) AS heroes,
               AVG(party_size) AS avg_party_size,
               MIN(start_time) AS first_match_ts, MAX(start_time) AS last_match_ts,
               SUM(duration_s) / 60.0 AS play_minutes
        FROM pm GROUP BY account_id, dt
    """)

    spark.sql(DDL_REGION_DAILY)
    spark.sql("""
        INSERT OVERWRITE lake.dws.region_daily
        SELECT region, dt,
               COUNT(DISTINCT match_id) AS matches,
               COUNT(DISTINCT account_id) AS players,
               COUNT(*) AS picks,
               SUM(CASE WHEN win THEN 1 ELSE 0 END) AS wins,
               SUM(CASE WHEN win THEN 1 ELSE 0 END) * 1.0 / COUNT(*) AS win_rate,
               AVG(duration_s) / 60.0 AS avg_duration_min
        FROM pm GROUP BY region, dt
    """)

    rec = reconcile(spark, [
        ("dwd_picks_to_hero_daily",
         "SELECT COUNT(*) FROM lake.dwd.dota_player_match",
         "SELECT SUM(picks) FROM lake.dws.hero_daily"),
        ("dwd_picks_to_region_daily",
         "SELECT COUNT(*) FROM lake.dwd.dota_player_match",
         "SELECT SUM(picks) FROM lake.dws.region_daily"),
        ("player_daily_matches_lte_dwd",
         "SELECT COUNT(*) FROM (SELECT DISTINCT account_id, dt FROM lake.dwd.dota_player_match)",
         "SELECT COUNT(*) FROM lake.dws.player_daily"),
    ], paths.REPORTS / "dws_dota_reconcile.json")

    stats = {"hero_daily": spark.table("lake.dws.hero_daily").count(),
             "player_daily": spark.table("lake.dws.player_daily").count(),
             "region_daily": spark.table("lake.dws.region_daily").count(),
             "elapsed_s": round(time.time() - t0, 1), "reconcile": rec}
    (paths.REPORTS / "dws_dota.json").write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    stop_spark(spark)
    return 0 if rec.get("_all_ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
