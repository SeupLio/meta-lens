"""数据倾斜实验（D1）：真实热点 key 下的 5 种 join 策略对比。

真实倾斜来源：`account_id` 的分布极度不均——少数账号（职业选手/长期玩家）有上万场对局，
中位数账号只有几十场。与「玩家画像」表（每个账号一行）做 join 时，这些热点 key 决定最慢 task。

对比：default（无 AQE）/ aqe（自适应倾斜 join）/ salt（加盐）/ broadcast（广播小表）/ split（热点拆分）
指标：墙钟耗时、shuffle 读写字节、最慢 task / 中位 task（倾斜比）、输出行数与校验和（必须一致）

用法：python jobs/spark/skew_experiment.py --mode salt --out experiments/D1/salt.json
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from common import paths  # noqa: E402
from common.provenance import write_result  # noqa: E402
from common.spark import get_spark, stop_spark  # noqa: E402

HOT_N = 3
SALT_N = 32


def stage_metrics(spark, app_id: str) -> dict:
    """从 Spark REST API 拉最近一个含 shuffle 的 stage 的 task 分布。

    SparkUI 在 4040 被占用时会自动换端口，因此以 uiWebUrl 为准，不能写死 4040。
    """
    import httpx

    ui = spark.sparkContext.uiWebUrl
    if not ui:
        return {}
    base = f"{ui.rstrip('/')}/api/v1/applications/{app_id}"
    try:
        stages = httpx.get(f"{base}/stages?status=complete", timeout=10).json()
    except Exception:  # noqa: BLE001
        return {}
    cands = [s for s in stages
             if (s.get("shuffleReadBytes") or 0) > 0 or (s.get("shuffleWriteBytes") or 0) > 0]
    if not cands:
        return {}
    stage_stats = []
    for st in cands:
        try:
            tasks = httpx.get(f"{base}/stages/{st['stageId']}/{st['attemptId']}/taskList", timeout=10).json()
        except Exception:  # noqa: BLE001
            continue
        durs = [float(t.get("duration", 0)) for t in tasks if t.get("duration") is not None]
        if not durs:
            continue
        durs_sorted = sorted(durs)
        med = statistics.median(durs)
        stage_stats.append({
            "stage_id": st["stageId"],
            "stage_name": st.get("name"),
            "shuffle_read_bytes": st.get("shuffleReadBytes", 0),
            "shuffle_write_bytes": st.get("shuffleWriteBytes", 0),
            "tasks": len(durs),
            "max_task_ms": max(durs),
            "median_task_ms": med,
            "skew_ratio": round(max(durs) / med, 2) if med else None,
            "p95_task_ms": durs_sorted[int(0.95 * (len(durs_sorted) - 1))],
        })
    if not stage_stats:
        return {}
    stage_stats.sort(key=lambda item: item["max_task_ms"], reverse=True)
    # Join stage 的名字通常包含 Join（sortMergeJoin / shuffledHashJoin / broadcast）。
    join_stage = next((item for item in stage_stats if "join" in (item["stage_name"] or "").lower()),
                      stage_stats[0])
    return {
        **join_stage,
        "join_stage_id": join_stage["stage_id"],
        "stages": stage_stats,
    }


def salted_join(big, right, key: str, n_salt: int, hot_keys: list):
    from pyspark.sql import functions as F

    is_hot = F.col(key).isin(hot_keys)
    big_s = big.withColumn("salt", F.when(is_hot, (F.rand(seed=7) * n_salt).cast("int")).otherwise(F.lit(0)))
    right_s = right.withColumn("salt", F.explode(
        F.when(is_hot, F.sequence(F.lit(0), F.lit(n_salt - 1))).otherwise(F.array(F.lit(0)))))
    return big_s.join(right_s, on=[key, "salt"], how="left").drop("salt")


def split_join(big, right, key: str, hot_keys: list):
    from pyspark.sql import functions as F

    is_hot = F.col(key).isin(hot_keys)
    hot = big.filter(is_hot).join(F.broadcast(right.filter(is_hot)), key, "left")
    # Spark 中 ~NULL 仍是 NULL；NULL key 必须归入 cold，否则 split 会静默丢行。
    cold = big.filter(~is_hot | F.col(key).isNull()).join(right.filter(~is_hot), key, "left")
    return hot.unionByName(cold)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", required=True, choices=["default", "aqe", "salt", "broadcast", "split"])
    ap.add_argument("--n-salt", type=int, default=SALT_N)
    ap.add_argument("--limit", type=int, default=0, help="只取前 N 行（0=全量）")
    ap.add_argument("--out", default="")
    a = ap.parse_args()

    extra = {"spark.sql.autoBroadcastJoinThreshold": "-1"}
    if a.mode == "aqe":
        extra.update({"spark.sql.adaptive.enabled": "true",
                      "spark.sql.adaptive.skewJoin.enabled": "true",
                      "spark.sql.adaptive.skewJoin.skewedPartitionFactor": "5",
                      "spark.sql.adaptive.skewJoin.skewedPartitionThresholdInBytes": "64m"})
    else:
        extra.update({"spark.sql.adaptive.enabled": "false",
                      "spark.sql.adaptive.skewJoin.enabled": "false"})
    if a.mode == "broadcast":
        extra["spark.sql.autoBroadcastJoinThreshold"] = str(64 * 1024 * 1024)
        extra["spark.sql.adaptive.enabled"] = "false"
    spark = get_spark(f"skew-{a.mode}", extra=extra)
    from pyspark.sql import functions as F

    t0 = time.time()
    pm = spark.table("lake.dwd.dota_player_match").select("match_id", "account_id", "hero_id", "win",
                                                          "gold_per_min", "duration_s")
    if a.limit:
        pm = pm.limit(a.limit)

    # 玩家画像：每个账号一行（真实表，规模 ≈ 账号数）
    profile = (spark.table("lake.dwd.dota_player_match")
               .groupBy("account_id")
               .agg(F.count("*").alias("career_matches"),
                    F.avg("gold_per_min").alias("career_gpm"),
                    F.countDistinct("hero_id").alias("hero_pool"))
               .where("account_id IS NOT NULL"))

    hot = [r["account_id"] for r in
           pm.groupBy("account_id").count().orderBy(F.desc("count")).limit(HOT_N).collect()]

    if a.mode == "salt":
        out = salted_join(pm, profile, "account_id", a.n_salt, hot)
    elif a.mode == "split":
        out = split_join(pm, profile, "account_id", hot)
    elif a.mode == "broadcast":
        out = pm.join(F.broadcast(profile), "account_id", "left")
    else:
        out = pm.join(profile, "account_id", "left")

    res = (out.groupBy("hero_id")
           .agg(F.count("*").alias("n"), F.avg("career_gpm").alias("avg_career_gpm"),
                F.sum("career_matches").alias("sum_career_matches")))
    # 物化（触发真实计算）
    rows = res.collect()
    elapsed = time.time() - t0

    checksum = sum(int(r["n"]) for r in rows)
    sig = round(sum((r["avg_career_gpm"] or 0) for r in rows), 3)
    metrics = {
        "mode": a.mode, "elapsed_s": round(elapsed, 2), "output_groups": len(rows),
        "output_rows": checksum, "checksum_avg_gpm": sig,
        "hot_keys": hot, "n_salt": a.n_salt if a.mode == "salt" else None,
    }
    metrics.update(stage_metrics(spark, spark.sparkContext.applicationId))
    out_path = a.out or f"experiments/D1/{a.mode}.json"
    write_result(paths.ROOT / out_path, metrics, {"mode": a.mode, "n_salt": a.n_salt, "limit": a.limit,
                                                  "hot_n": HOT_N}, seed=7,
                 extra={"app_id": spark.sparkContext.applicationId})
    print(json.dumps(metrics, ensure_ascii=False, indent=2))
    stop_spark(spark)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
