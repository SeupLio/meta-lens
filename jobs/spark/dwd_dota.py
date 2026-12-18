"""DWD 层（游戏域）：ODS 原始 JSON → 对局明细 / 玩家对局明细 / 维表。

关键处理：
- 用显式 schema 解析 JSON（不用 infer，避免脏数据改变类型）；
- 派生字段：is_radiant / win / dt / patch_key / region（由 cluster 映射）/ duration_s；
- 去重：同一 (match_id, account_id) 只保留一行（Explorer 分页边界可能重叠）；
- 维表：hero（来自 /heroStats）、patch（来自数据的版本边界）、region_map（cluster 前缀）。
- 行数守恒：DWD 行数必须等于 ODS 去重后的行数（写入 reports/dwd_dota_reconcile.json）。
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

PAYLOAD_SCHEMA = """
  match_id BIGINT, account_id BIGINT, player_slot INT, hero_id INT,
  kills INT, deaths INT, assists INT, gold_per_min INT, xp_per_min INT,
  last_hits INT, denies INT, hero_damage INT, tower_damage BIGINT, hero_healing BIGINT,
  level INT, net_worth INT, lane INT, lane_role INT, is_roaming BOOLEAN, party_size INT,
  firstblood_claimed BOOLEAN, stuns DOUBLE, leaver_status INT,
  start_time BIGINT, duration INT, game_mode INT, lobby_type INT, radiant_win BOOLEAN,
  cluster INT, version INT, first_blood_time INT, radiant_score INT, dire_score INT
"""

DDL_PLAYER_MATCH = """
CREATE TABLE IF NOT EXISTS lake.dwd.dota_player_match (
  match_id BIGINT, account_id BIGINT, player_slot INT, is_radiant BOOLEAN, win BOOLEAN,
  hero_id INT, kills INT, deaths INT, assists INT, gold_per_min INT, xp_per_min INT,
  last_hits INT, denies INT, hero_damage INT, tower_damage BIGINT, hero_healing BIGINT,
  level INT, net_worth INT, lane INT, lane_role INT, is_roaming BOOLEAN, party_size INT,
  firstblood_claimed BOOLEAN, stuns DOUBLE, leaver_status INT,
  rank_tier INT, region STRING, patch_key STRING, version INT, game_mode INT, lobby_type INT,
  duration_s INT, start_time TIMESTAMP, dt DATE
) USING iceberg PARTITIONED BY (dt)
TBLPROPERTIES ('write.target-file-size-bytes'='134217728', 'write.distribution-mode'='hash')
"""

DDL_MATCH = """
CREATE TABLE IF NOT EXISTS lake.dwd.dota_match (
  match_id BIGINT, dt DATE, start_time TIMESTAMP, duration_s INT, game_mode INT, lobby_type INT,
  radiant_win BOOLEAN, radiant_score INT, dire_score INT, first_blood_time INT,
  cluster INT, region STRING, patch_key STRING, version INT, n_players INT, avg_rank_tier DOUBLE
) USING iceberg PARTITIONED BY (dt)
TBLPROPERTIES ('write.target-file-size-bytes'='134217728')
"""

DDL_HERO = """
CREATE TABLE IF NOT EXISTS lake.dim.hero (
  hero_id INT, hero_name STRING, primary_attr STRING, attack_type STRING, role STRING,
  roles STRING, legs INT, base_health INT, base_mana INT, move_speed INT
) USING iceberg
"""

DDL_PATCH = """
CREATE TABLE IF NOT EXISTS lake.dim.patch (
  patch_key STRING, patch_name STRING, version INT, patch_seq INT,
  release_date DATE, first_match_ts TIMESTAMP, last_match_ts TIMESTAMP, matches BIGINT
) USING iceberg
"""

DDL_REGION = """
CREATE TABLE IF NOT EXISTS lake.dim.region_map (
  cluster_prefix INT, region STRING
) USING iceberg
"""

# cluster 前缀 → 大区（Valve 机房编号；公开资料整理的业务口径）
REGION_MAP = [
    (11, "NA"), (12, "NA"), (13, "EU"), (14, "SEA"), (15, "SEA"), (16, "OCE"),
    (18, "EU"), (19, "EU"), (20, "SA"), (21, "AF"), (22, "CN"), (23, "SA"), (24, "SA"),
    (25, "SEA"), (26, "ME"), (27, "NA"), (28, "NA"), (29, "EU"), (30, "EU"), (31, "SEA"),
    (32, "SEA"), (33, "CN"), (34, "CN"), (35, "SEA"), (36, "SEA"), (37, "SA"), (38, "EU"),
]


def build_dims(spark) -> None:
    from pyspark.sql import functions as F

    hero_json = paths.RAW / "opendota" / "hero_stats.json"
    if hero_json.exists():
        data = json.loads(hero_json.read_text(encoding="utf-8"))
        rows = []
        for h in data:
            roles = h.get("roles") or []
            rows.append((int(h["id"]), h.get("localized_name") or h.get("name"),
                         h.get("primary_attr"), h.get("attack_type"),
                         roles[0] if roles else "unknown", ",".join(roles),
                         int(h.get("legs") or 0), int(h.get("base_health") or 0),
                         int(h.get("base_mana") or 0), int(h.get("move_speed") or 0)))
        spark.sql(DDL_HERO)
        df = spark.createDataFrame(rows, "hero_id INT, hero_name STRING, primary_attr STRING, attack_type STRING, "
                                         "role STRING, roles STRING, legs INT, base_health INT, base_mana INT, "
                                         "move_speed INT")
        df.writeTo("lake.dim.hero").createOrReplace()

    spark.sql(DDL_REGION)
    spark.createDataFrame(REGION_MAP, "cluster_prefix INT, region STRING") \
        .writeTo("lake.dim.region_map").createOrReplace()


def build_patch_dim(spark) -> None:
    spark.sql(DDL_PATCH)
    spark.sql("""
        INSERT OVERWRITE lake.dim.patch
        SELECT CONCAT('v', CAST(version AS STRING)) AS patch_key,
               CONCAT('patch_v', CAST(version AS STRING)) AS patch_name,
               version,
               DENSE_RANK() OVER (ORDER BY MIN(ts)) AS patch_seq,
               CAST(MIN(ts) AS DATE) AS release_date,
               MIN(ts) AS first_match_ts, MAX(ts) AS last_match_ts, COUNT(*) AS matches
        FROM (SELECT version, start_time AS ts FROM lake.dwd.dota_match WHERE version IS NOT NULL)
        GROUP BY version
    """)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=0, help="只处理最近 N 天分区（0=全量）")
    a = ap.parse_args()

    spark = get_spark("dwd-dota")
    ensure_db(spark, "dwd", "dim")
    t0 = time.time()
    from pyspark.sql import functions as F

    # 维表必须先建：DWD 的 region 维度要 join region_map
    build_dims(spark)

    raw = spark.table("lake.ods.dota_player_match_raw")
    if a.days:
        max_dt = spark.sql("SELECT MAX(dt) m FROM lake.ods.dota_player_match_raw").collect()[0]["m"]
        raw = raw.where(F.col("dt") >= F.date_sub(F.lit(max_dt), a.days))
        raw.createOrReplaceTempView("ods_raw")
    else:
        raw.createOrReplaceTempView("ods_raw")

    spark.sql(DDL_PLAYER_MATCH)
    spark.sql(DDL_MATCH)
    # 兼容旧版本表结构：缺列则补上（Iceberg 支持 ADD COLUMN）
    for stmt in ("ALTER TABLE lake.dwd.dota_player_match ADD COLUMN IF NOT EXISTS version INT",
                 "ALTER TABLE lake.dwd.dota_player_match ADD COLUMNS (version INT)"):
        try:
            spark.sql(stmt)
            break
        except Exception:  # noqa: BLE001, S110
            pass

    parsed = (spark.table("ods_raw")
              .select(F.from_json("payload", PAYLOAD_SCHEMA).alias("j"))
              .select("j.*")
              .where("match_id IS NOT NULL AND hero_id IS NOT NULL AND start_time IS NOT NULL"))

    # 机房 → 大区；版本 → patch_key
    region_df = spark.table("lake.dim.region_map")
    parsed = parsed.withColumn("cluster_prefix", F.floor(F.col("cluster") / 10).cast("int")) \
        .join(region_df, "cluster_prefix", "left") \
        .withColumn("region", F.coalesce("region", F.lit("OTHER"))) \
        .drop("cluster_prefix")

    pm = (parsed
          .withColumn("is_radiant", F.col("player_slot") < 128)
          .withColumn("win", F.when(F.col("is_radiant"), F.col("radiant_win"))
                      .otherwise(~F.col("radiant_win")))
          .withColumn("duration_s", F.col("duration"))
          .withColumn("start_time_ts", F.to_timestamp(F.from_unixtime("start_time")))
          .withColumn("dt", F.to_date(F.col("start_time_ts")))
          .withColumn("patch_key", F.concat(F.lit("v"), F.col("version").cast("string")))
          .withColumn("rank_tier", F.lit(0))
          .select("match_id", "account_id", "player_slot", "is_radiant", "win", "hero_id",
                  "kills", "deaths", "assists", "gold_per_min", "xp_per_min", "last_hits", "denies",
                  "hero_damage", "tower_damage", "hero_healing", "level", "net_worth", "lane",
                  "lane_role", "is_roaming", "party_size", "firstblood_claimed", "stuns",
                  "leaver_status", "rank_tier", "region", "patch_key", "version", "game_mode", "lobby_type",
                  "duration_s", F.col("start_time_ts").alias("start_time"), "dt")
          .dropDuplicates(["match_id", "account_id"]))

    # 坏数据隔离：不足 10 人或胜负方不为 5 的对局（Explorer 窗口边界/未解析对局）进 quarantine，不进 DWD
    spark.sql("CREATE NAMESPACE IF NOT EXISTS lake.quality")
    spark.sql("""
        CREATE TABLE IF NOT EXISTS lake.quality.match_quarantine (
          match_id BIGINT, n_players BIGINT, n_winners BIGINT, reason STRING, dt DATE
        ) USING iceberg PARTITIONED BY (dt)
    """)
    chk = (pm.groupBy("match_id", "dt")
           .agg(F.count("*").alias("n_players"), F.sum(F.col("win").cast("int")).alias("n_winners")))
    bad = (chk.where("n_players <> 10 OR n_winners <> 5")
           .withColumn("reason", F.when(F.col("n_players") < 10, "incomplete_match")
                       .otherwise("winner_side_mismatch")))
    bad.writeTo("lake.quality.match_quarantine").overwritePartitions()
    n_bad = spark.table("lake.quality.match_quarantine").count()
    pm = pm.join(bad.select("match_id").distinct(), "match_id", "left_anti")

    pm.writeTo("lake.dwd.dota_player_match").overwritePartitions()
    n_pm = spark.table("lake.dwd.dota_player_match").count()

    # 对局粒度：从玩家明细聚合，保证两表自洽
    dm = (pm.groupBy("match_id", "dt", "start_time", "duration_s", "game_mode", "lobby_type",
                     "region", "patch_key", "version")
          .agg(F.max(F.when(F.col("is_radiant"), F.col("win")).otherwise(False)).alias("radiant_win"),
               F.count("*").alias("n_players"),
               F.avg("rank_tier").alias("avg_rank_tier"))
          .withColumn("radiant_score", F.lit(None).cast("int"))
          .withColumn("dire_score", F.lit(None).cast("int"))
          .withColumn("first_blood_time", F.lit(None).cast("int"))
          .withColumn("cluster", F.lit(None).cast("int"))
          .select("match_id", "dt", "start_time", "duration_s", "game_mode", "lobby_type",
                  "radiant_win", "radiant_score", "dire_score", "first_blood_time", "cluster",
                  "region", "patch_key", "version", "n_players", "avg_rank_tier"))
    dm.writeTo("lake.dwd.dota_match").overwritePartitions()
    n_dm = spark.table("lake.dwd.dota_match").count()

    build_patch_dim(spark)

    rec = reconcile(spark, [
        ("ods_to_dwd_player_match",
         "SELECT COUNT(*) FROM (SELECT DISTINCT o.match_id, o.account_id FROM lake.ods.dota_player_match_raw o "
         "LEFT ANTI JOIN lake.quality.match_quarantine q ON o.match_id = q.match_id)",
         "SELECT COUNT(*) FROM lake.dwd.dota_player_match"),
        ("players_per_match_10",
         "SELECT COUNT(*) FROM (SELECT match_id FROM lake.dwd.dota_player_match GROUP BY match_id HAVING COUNT(*) <> 10)",
         "SELECT 0"),
        ("winner_side_5",
         "SELECT COUNT(*) FROM (SELECT match_id FROM lake.dwd.dota_player_match GROUP BY match_id "
         "HAVING SUM(CASE WHEN win THEN 1 ELSE 0 END) NOT IN (5))",
         "SELECT 0"),
    ], paths.REPORTS / "dwd_dota_reconcile.json")

    stats = {"player_match_rows": n_pm, "match_rows": n_dm, "quarantined_matches": n_bad,
             "elapsed_s": round(time.time() - t0, 1),
             "reconcile": rec, "patches": spark.table("lake.dim.patch").count(),
             "heroes": spark.table("lake.dim.hero").count()}
    (paths.REPORTS / "dwd_dota.json").write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    stop_spark(spark)
    return 0 if rec.get("_all_ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
