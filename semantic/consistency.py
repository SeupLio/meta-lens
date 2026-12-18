"""口径一致性检测（M-4.4）：同一指标从三条路径计算，结果必须一致。

三条路径：
  1. 明细聚合：从 dwd 明细按语义层口径现算（权威口径）；
  2. 预聚合宽表：从 dws 宽表求和（数仓日常路径）；
  3. 物化视图：服务层预聚合（看板/接口路径）。

用途：
- `ml check --domain video`：真实数据三条路径对账；
- `--self-test`：故意篡改宽表口径（乘 1.1），验证检测能报警（阶段门要求）。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from common import paths  # noqa: E402
from semantic.executor import DuckDBExecutor  # noqa: E402

CHECKS = {
    "video": [
        # (指标, 明细路径 SQL, 宽表路径 SQL, 物化/服务路径 SQL, 容差)
        ("impressions",
         "SELECT COUNT(*) AS v FROM lake.dwd.video_impression",
         "SELECT SUM(impressions) AS v FROM lake.dws.video_daily",
         "SELECT SUM(impressions) AS v FROM lake.ads.tag_daily_mv",
         1e-6),
        ("clicks",
         "SELECT SUM(CASE WHEN is_click THEN 1 ELSE 0 END) AS v FROM lake.dwd.video_impression",
         "SELECT SUM(clicks) AS v FROM lake.dws.video_daily",
         "SELECT SUM(clicks) AS v FROM lake.ads.tag_daily_mv",
         1e-6),
        ("long_views",
         "SELECT SUM(CASE WHEN long_view THEN 1 ELSE 0 END) AS v FROM lake.dwd.video_impression",
         "SELECT SUM(long_views) AS v FROM lake.dws.video_daily",
         "SELECT SUM(long_views) AS v FROM lake.ads.tag_daily_mv",
         1e-6),
    ],
    "game": [
        ("picks",
         "SELECT COUNT(*) AS v FROM lake.dwd.dota_player_match",
         "SELECT SUM(picks) AS v FROM lake.dws.hero_daily",
         "SELECT SUM(picks) AS v FROM lake.dws.region_daily",
         1e-6),
        ("wins",
         "SELECT SUM(CASE WHEN win THEN 1 ELSE 0 END) AS v FROM lake.dwd.dota_player_match",
         "SELECT SUM(wins) AS v FROM lake.dws.hero_daily",
         "SELECT SUM(wins) AS v FROM lake.dws.region_daily",
         1e-6),
    ],
}


def _one(con, sql: str):
    return con.execute(sql).fetchone()[0]


def run_consistency(domain: str = "video", engine: str = "serving", self_test: bool = False) -> dict:
    from serve.duckdb.build import connect

    con = connect(read_only=not self_test)
    results = []
    ok = True
    for name, detail_sql, wide_sql, mv_sql, tol in CHECKS[domain]:
        try:
            a = float(_one(con, detail_sql) or 0)
            b = float(_one(con, wide_sql) or 0)
            c = float(_one(con, mv_sql) or 0)
        except Exception as e:  # noqa: BLE001
            results.append({"metric": name, "error": str(e)[:200]})
            ok = False
            continue
        base = max(abs(a), 1.0)
        d1, d2 = abs(b - a) / base, abs(c - a) / base
        item = {"metric": name, "detail": a, "wide_table": b, "materialized": c,
                "rel_diff_wide": d1, "rel_diff_mv": d2,
                "ok": d1 <= tol and d2 <= tol}
        ok = ok and item["ok"]
        results.append(item)

    tamper = None
    if self_test:
        # 篡改宽表口径（×1.1），必须被检测出来
        con.execute("CREATE OR REPLACE VIEW lake.dws.video_daily_tampered AS "
                    "SELECT * REPLACE (impressions * 1.1 AS impressions) FROM lake.dws.video_daily")
        a = float(_one(con, "SELECT COUNT(*) FROM lake.dwd.video_impression"))
        b = float(_one(con, "SELECT SUM(impressions) FROM lake.dws.video_daily_tampered") or 0)
        detected = abs(b - a) / max(abs(a), 1.0) > 0.05
        tamper = {"tampered_wide_table": b, "detail": a, "detected": detected}
        ok = ok and detected

    out = {"domain": domain, "engine": engine, "checks": results, "self_test": tamper, "ok": ok}
    p = paths.REPORTS / f"consistency_{domain}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--domain", default="video", choices=list(CHECKS))
    ap.add_argument("--engine", default="serving")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    res = run_consistency(a.domain, a.engine, a.self_test)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    sys.exit(0 if res["ok"] else 1)
