"""50 个黄金测试用例：MetricQL 查询 + **手写 SQL**（期望值的唯一来源）。

规则（对应 G-M4 的“不得自证循环”）：
- 这里的 SQL 全部手写，不 import 编译器、不调用 compile()；
- 用例覆盖：单模型/跨模型、比率、派生、占比、累计、过滤下推、时间粒度、having、排序、
  扇出陷阱、count_distinct 去重；
- 期望值 = 手写 SQL 在 fixtures/dataset.py 上的执行结果，与编译器产出的 SQL 逐行比对。
"""
from __future__ import annotations

PM = "lake.dwd.dota_player_match"
DM = "lake.dwd.dota_match"

WINS = "SUM(CASE WHEN win THEN 1 ELSE 0 END)"
LOSSES = "SUM(CASE WHEN win THEN 0 ELSE 1 END)"
PICKS = "COUNT(*)"

CASES: list[dict] = [
    # ---------------- 单模型、无维度 ----------------
    dict(name="01_picks_total", q={"metrics": ["picks"]},
         sql=f"SELECT {PICKS} AS picks FROM {PM}"),
    dict(name="02_wins_total", q={"metrics": ["wins"]},
         sql=f"SELECT {WINS} AS wins FROM {PM}"),
    dict(name="03_win_rate_total", q={"metrics": ["win_rate"]},
         sql=f"SELECT {WINS}::DOUBLE / NULLIF({PICKS},0) AS win_rate FROM {PM}"),
    dict(name="04_matches_total", q={"metrics": ["matches"]},
         sql=f"SELECT COUNT(DISTINCT match_id) AS matches FROM {PM}"),
    dict(name="05_active_players", q={"metrics": ["active_players"]},
         sql=f"SELECT COUNT(DISTINCT account_id) AS active_players FROM {PM}"),
    dict(name="06_distinct_heroes", q={"metrics": ["distinct_heroes"]},
         sql=f"SELECT COUNT(DISTINCT hero_id) AS distinct_heroes FROM {PM}"),
    dict(name="07_kda_total", q={"metrics": ["kda"]},
         sql=f"SELECT SUM(kills+assists)::DOUBLE / NULLIF(SUM(deaths),0) AS kda FROM {PM}"),
    dict(name="08_avg_gpm", q={"metrics": ["avg_gpm"]},
         sql=f"SELECT AVG(gold_per_min) AS avg_gpm FROM {PM}"),
    dict(name="09_avg_duration_min", q={"metrics": ["avg_match_duration_min"]},
         sql=f"SELECT AVG(duration_s)/60.0 AS avg_match_duration_min FROM {PM}"),
    dict(name="10_kills_per_match", q={"metrics": ["kills_per_match"]},
         sql=f"SELECT SUM(kills)::DOUBLE / NULLIF(COUNT(DISTINCT match_id),0) AS kills_per_match FROM {PM}"),

    # ---------------- 单维度 ----------------
    dict(name="11_picks_by_hero", q={"metrics": ["picks"], "group_by": ["player_match__hero_id"]},
         sql=f"SELECT hero_id AS player_match__hero_id, {PICKS} AS picks FROM {PM} GROUP BY hero_id"),
    dict(name="12_win_rate_by_hero", q={"metrics": ["win_rate"], "group_by": ["player_match__hero_id"]},
         sql=f"SELECT hero_id AS player_match__hero_id, {WINS}::DOUBLE/NULLIF({PICKS},0) AS win_rate "
             f"FROM {PM} GROUP BY hero_id"),
    dict(name="13_win_rate_by_region", q={"metrics": ["win_rate"], "group_by": ["player_match__region"]},
         sql=f"SELECT region AS player_match__region, {WINS}::DOUBLE/NULLIF({PICKS},0) AS win_rate "
             f"FROM {PM} GROUP BY region"),
    dict(name="14_win_rate_by_lane", q={"metrics": ["win_rate"], "group_by": ["player_match__lane_role"]},
         sql=f"SELECT lane_role AS player_match__lane_role, {WINS}::DOUBLE/NULLIF({PICKS},0) AS win_rate "
             f"FROM {PM} GROUP BY lane_role"),
    dict(name="15_picks_by_region_hero",
         q={"metrics": ["picks"], "group_by": ["player_match__region", "player_match__hero_id"]},
         sql=f"SELECT region AS player_match__region, hero_id AS player_match__hero_id, {PICKS} AS picks "
             f"FROM {PM} GROUP BY region, hero_id"),
    dict(name="16_kda_by_hero", q={"metrics": ["kda"], "group_by": ["player_match__hero_id"]},
         sql=f"SELECT hero_id AS player_match__hero_id, SUM(kills+assists)::DOUBLE/NULLIF(SUM(deaths),0) AS kda "
             f"FROM {PM} GROUP BY hero_id"),
    dict(name="17_avg_gpm_by_region", q={"metrics": ["avg_gpm"], "group_by": ["player_match__region"]},
         sql=f"SELECT region AS player_match__region, AVG(gold_per_min) AS avg_gpm FROM {PM} GROUP BY region"),
    dict(name="18_deaths_per_match_by_hero",
         q={"metrics": ["deaths_per_match"], "group_by": ["player_match__hero_id"]},
         sql=f"SELECT hero_id AS player_match__hero_id, "
             f"SUM(deaths)::DOUBLE/NULLIF(COUNT(DISTINCT match_id),0) AS deaths_per_match FROM {PM} GROUP BY hero_id"),
    dict(name="19_hero_damage_by_hero", q={"metrics": ["hero_damage"], "group_by": ["player_match__hero_id"]},
         sql=f"SELECT hero_id AS player_match__hero_id, SUM(hero_damage) AS hero_damage FROM {PM} GROUP BY hero_id"),
    dict(name="20_tower_damage_by_region", q={"metrics": ["tower_damage"], "group_by": ["player_match__region"]},
         sql=f"SELECT region AS player_match__region, SUM(tower_damage) AS tower_damage FROM {PM} GROUP BY region"),

    # ---------------- 跨模型：英雄维表（多对一） ----------------
    dict(name="21_win_rate_by_hero_name",
         q={"metrics": ["win_rate"], "group_by": ["hero__hero_name"]},
         sql=f"SELECT h.hero_name AS hero__hero_name, {WINS}::DOUBLE/NULLIF({PICKS},0) AS win_rate "
             f"FROM {PM} p LEFT JOIN lake.dim.hero h ON p.hero_id=h.hero_id GROUP BY h.hero_name"),
    dict(name="22_picks_by_primary_attr",
         q={"metrics": ["picks"], "group_by": ["hero__primary_attr"]},
         sql=f"SELECT h.primary_attr AS hero__primary_attr, {PICKS} AS picks "
             f"FROM {PM} p LEFT JOIN lake.dim.hero h ON p.hero_id=h.hero_id GROUP BY h.primary_attr"),
    dict(name="23_win_rate_by_primary_attr",
         q={"metrics": ["win_rate"], "group_by": ["hero__primary_attr"]},
         sql=f"SELECT h.primary_attr AS hero__primary_attr, {WINS}::DOUBLE/NULLIF({PICKS},0) AS win_rate "
             f"FROM {PM} p LEFT JOIN lake.dim.hero h ON p.hero_id=h.hero_id GROUP BY h.primary_attr"),
    dict(name="24_picks_by_role", q={"metrics": ["picks"], "group_by": ["hero__role"]},
         sql=f"SELECT h.role AS hero__role, {PICKS} AS picks "
             f"FROM {PM} p LEFT JOIN lake.dim.hero h ON p.hero_id=h.hero_id GROUP BY h.role"),
    dict(name="25_win_rate_by_hero_name_region",
         q={"metrics": ["win_rate"], "group_by": ["hero__hero_name", "player_match__region"]},
         sql=f"SELECT h.hero_name AS hero__hero_name, p.region AS player_match__region, "
             f"{WINS}::DOUBLE/NULLIF({PICKS},0) AS win_rate "
             f"FROM {PM} p LEFT JOIN lake.dim.hero h ON p.hero_id=h.hero_id "
             f"GROUP BY h.hero_name, p.region"),

    # ---------------- 跨模型：补丁维表 ----------------
    dict(name="26_win_rate_by_patch", q={"metrics": ["win_rate"], "group_by": ["patch__patch_name"]},
         sql=f"SELECT pa.patch_name AS patch__patch_name, {WINS}::DOUBLE/NULLIF({PICKS},0) AS win_rate "
             f"FROM {PM} p LEFT JOIN lake.dim.patch pa ON p.patch_key=pa.patch_key GROUP BY pa.patch_name"),
    dict(name="27_picks_by_patch", q={"metrics": ["picks"], "group_by": ["patch__patch_name"]},
         sql=f"SELECT pa.patch_name AS patch__patch_name, {PICKS} AS picks "
             f"FROM {PM} p LEFT JOIN lake.dim.patch pa ON p.patch_key=pa.patch_key GROUP BY pa.patch_name"),

    # ---------------- 扇出陷阱：两个语义模型同时出指标 ----------------
    dict(name="28_fanout_picks_and_matches_by_dt",
         q={"metrics": ["picks", "match_count"], "group_by": ["player_match__dt"]},
         sql=f"""WITH a AS (SELECT dt, {PICKS} AS picks FROM {PM} GROUP BY dt),
                      b AS (SELECT dt, COUNT(DISTINCT match_id) AS match_count FROM {DM} GROUP BY dt)
                 SELECT COALESCE(a.dt, b.dt) AS player_match__dt, a.picks, b.match_count
                 FROM a FULL OUTER JOIN b ON a.dt=b.dt"""),
    dict(name="29_picks_and_avg_match_duration_by_dt",
         q={"metrics": ["picks", "avg_match_duration_s"], "group_by": ["player_match__dt"]},
         sql=f"""WITH a AS (SELECT dt, {PICKS} AS picks FROM {PM} GROUP BY dt),
                      b AS (SELECT dt, AVG(duration_s) AS avg_match_duration_s FROM {DM} GROUP BY dt)
                 SELECT COALESCE(a.dt,b.dt) AS player_match__dt, a.picks, b.avg_match_duration_s
                 FROM a FULL OUTER JOIN b ON a.dt=b.dt"""),
    dict(name="30_win_rate_and_radiant_wins_by_dt",
         q={"metrics": ["win_rate", "radiant_win_count"], "group_by": ["player_match__dt"]},
         sql=f"""WITH a AS (SELECT dt, {WINS}::DOUBLE/NULLIF({PICKS},0) AS win_rate FROM {PM} GROUP BY dt),
                      b AS (SELECT dt, SUM(CASE WHEN radiant_win THEN 1 ELSE 0 END) AS radiant_win_count
                            FROM {DM} GROUP BY dt)
                 SELECT COALESCE(a.dt,b.dt) AS player_match__dt, a.win_rate, b.radiant_win_count
                 FROM a FULL OUTER JOIN b ON a.dt=b.dt"""),

    # ---------------- 过滤下推 ----------------
    dict(name="31_picks_filter_region", q={"metrics": ["picks"], "where": [{"dim": "player_match__region",
                                                                          "op": "eq", "value": "CN"}]},
         sql=f"SELECT {PICKS} AS picks FROM {PM} WHERE region = 'CN'"),
    dict(name="32_win_rate_filter_lane_in",
         q={"metrics": ["win_rate"], "where": [{"dim": "player_match__lane_role", "op": "in", "value": [1, 2]}]},
         sql=f"SELECT {WINS}::DOUBLE/NULLIF({PICKS},0) AS win_rate FROM {PM} WHERE lane_role IN (1,2)"),
    dict(name="33_picks_filter_hero", q={"metrics": ["picks"],
                                        "where": [{"dim": "player_match__hero_id", "op": "eq", "value": 1}]},
         sql=f"SELECT {PICKS} AS picks FROM {PM} WHERE hero_id = 1"),
    dict(name="34_win_rate_filter_region_and_party",
         q={"metrics": ["win_rate"], "where": [
             {"dim": "player_match__region", "op": "in", "value": ["CN", "SEA"]},
             {"dim": "player_match__party_size", "op": "gte", "value": 2}]},
         sql=f"SELECT {WINS}::DOUBLE/NULLIF({PICKS},0) AS win_rate FROM {PM} "
             f"WHERE region IN ('CN','SEA') AND party_size >= 2"),
    dict(name="35_kda_filter_game_mode",
         q={"metrics": ["kda"], "where": [{"dim": "player_match__game_mode", "op": "eq", "value": 22}]},
         sql=f"SELECT SUM(kills+assists)::DOUBLE/NULLIF(SUM(deaths),0) AS kda FROM {PM} WHERE game_mode = 22"),
    dict(name="36_filter_on_joined_dim",
         q={"metrics": ["picks"], "where": [{"dim": "hero__primary_attr", "op": "eq", "value": "int"}]},
         sql=f"SELECT {PICKS} AS picks FROM {PM} p LEFT JOIN lake.dim.hero h ON p.hero_id=h.hero_id "
             f"WHERE h.primary_attr = 'int'"),

    # ---------------- 时间粒度 ----------------
    dict(name="37_picks_by_day", q={"metrics": ["picks"],
                                   "time": {"dimension": "player_match__dt", "grain": "day",
                                            "start": "2026-06-01", "end": "2026-06-02"}},
         sql=f"SELECT DATE_TRUNC('day', dt) AS player_match__dt__day, {PICKS} AS picks FROM {PM} "
             f"WHERE dt BETWEEN DATE '2026-06-01' AND DATE '2026-06-02' GROUP BY DATE_TRUNC('day', dt)"),
    dict(name="38_win_rate_by_month", q={"metrics": ["win_rate"],
                                        "time": {"dimension": "player_match__dt", "grain": "month",
                                                 "start": "2026-06-01", "end": "2026-06-30"}},
         sql=f"SELECT DATE_TRUNC('month', dt) AS player_match__dt__month, "
             f"{WINS}::DOUBLE/NULLIF({PICKS},0) AS win_rate FROM {PM} "
             f"WHERE dt BETWEEN DATE '2026-06-01' AND DATE '2026-06-30' GROUP BY DATE_TRUNC('month', dt)"),
    dict(name="39_matches_by_week", q={"metrics": ["matches"],
                                      "time": {"dimension": "player_match__dt", "grain": "week",
                                               "start": "2026-06-01", "end": "2026-06-30"}},
         sql=f"SELECT DATE_TRUNC('week', dt) AS player_match__dt__week, COUNT(DISTINCT match_id) AS matches "
             f"FROM {PM} WHERE dt BETWEEN DATE '2026-06-01' AND DATE '2026-06-30' "
             f"GROUP BY DATE_TRUNC('week', dt)"),
    dict(name="40_picks_by_day_filter_region",
         q={"metrics": ["picks"], "where": [{"dim": "player_match__region", "op": "eq", "value": "CN"}],
            "time": {"dimension": "player_match__dt", "grain": "day", "start": "2026-06-01", "end": "2026-06-02"}},
         sql=f"SELECT DATE_TRUNC('day', dt) AS player_match__dt__day, {PICKS} AS picks FROM {PM} "
             f"WHERE dt BETWEEN DATE '2026-06-01' AND DATE '2026-06-02' AND region = 'CN' "
             f"GROUP BY DATE_TRUNC('day', dt)"),

    # ---------------- 占比指标（share） ----------------
    dict(name="41_pick_rate_by_hero",
         q={"metrics": ["pick_rate"], "group_by": ["player_match__hero_id"],
            "time": {"dimension": "player_match__dt", "grain": "day", "start": "2026-06-01", "end": "2026-06-02"}},
         sql=f"""WITH a AS (SELECT DATE_TRUNC('day', dt) AS d, hero_id, {PICKS} AS picks FROM {PM}
                            WHERE dt BETWEEN DATE '2026-06-01' AND DATE '2026-06-02'
                            GROUP BY DATE_TRUNC('day', dt), hero_id)
                 SELECT d AS player_match__dt__day, hero_id AS player_match__hero_id,
                        picks::DOUBLE / NULLIF(SUM(picks) OVER (PARTITION BY d), 0) AS pick_rate
                 FROM a"""),
    dict(name="42_pick_rate_overall",
         q={"metrics": ["pick_rate"], "group_by": ["player_match__hero_id"],
            "time": {"dimension": "player_match__dt", "grain": "month", "start": "2026-06-01",
                     "end": "2026-06-30"}},
         sql=f"""WITH a AS (SELECT DATE_TRUNC('month', dt) AS d, hero_id, {PICKS} AS picks FROM {PM}
                            WHERE dt BETWEEN DATE '2026-06-01' AND DATE '2026-06-30'
                            GROUP BY DATE_TRUNC('month', dt), hero_id)
                 SELECT d AS player_match__dt__month, hero_id AS player_match__hero_id,
                        picks::DOUBLE / NULLIF(SUM(picks) OVER (PARTITION BY d), 0) AS pick_rate FROM a"""),

    # ---------------- 累计指标 ----------------
    dict(name="43_matches_cum_by_day",
         q={"metrics": ["matches_cum"],
            "time": {"dimension": "player_match__dt", "grain": "day", "start": "2026-06-01", "end": "2026-06-02"}},
         sql=f"""WITH a AS (SELECT DATE_TRUNC('day', dt) AS d, COUNT(DISTINCT match_id) AS matches FROM {PM}
                            WHERE dt BETWEEN DATE '2026-06-01' AND DATE '2026-06-02'
                            GROUP BY DATE_TRUNC('day', dt))
                 SELECT d AS player_match__dt__day,
                        SUM(matches) OVER (ORDER BY d) AS matches_cum FROM a"""),
    dict(name="44_wins_cum_by_day",
         q={"metrics": ["wins_cum"],
            "time": {"dimension": "player_match__dt", "grain": "day", "start": "2026-06-01", "end": "2026-06-02"}},
         sql=f"""WITH a AS (SELECT DATE_TRUNC('day', dt) AS d, {WINS} AS wins FROM {PM}
                            WHERE dt BETWEEN DATE '2026-06-01' AND DATE '2026-06-02'
                            GROUP BY DATE_TRUNC('day', dt))
                 SELECT d AS player_match__dt__day, SUM(wins) OVER (ORDER BY d) AS wins_cum FROM a"""),

    # ---------------- having / 排序 / 多指标 ----------------
    dict(name="45_win_rate_having_picks",
         q={"metrics": ["picks", "win_rate"], "group_by": ["player_match__hero_id"],
            "having": [{"metric": "win_rate", "op": "gt", "value": 0.5}]},
         sql=f"""WITH a AS (SELECT hero_id, {PICKS} AS picks, {WINS}::DOUBLE/NULLIF({PICKS},0) AS win_rate
                            FROM {PM} GROUP BY hero_id)
                 SELECT hero_id AS player_match__hero_id, picks, win_rate FROM a WHERE win_rate > 0.5"""),
    dict(name="46_picks_order_limit",
         q={"metrics": ["picks"], "group_by": ["player_match__hero_id"],
            "order_by": [{"metric": "picks", "desc": True}], "limit": 2},
         sql=f"SELECT hero_id AS player_match__hero_id, {PICKS} AS picks FROM {PM} GROUP BY hero_id "
             f"ORDER BY picks DESC LIMIT 2"),
    dict(name="47_multi_metrics_by_region",
         q={"metrics": ["picks", "wins", "win_rate", "kda"], "group_by": ["player_match__region"]},
         sql=f"SELECT region AS player_match__region, {PICKS} AS picks, {WINS} AS wins, "
             f"{WINS}::DOUBLE/NULLIF({PICKS},0) AS win_rate, "
             f"SUM(kills+assists)::DOUBLE/NULLIF(SUM(deaths),0) AS kda FROM {PM} GROUP BY region"),
    dict(name="48_loss_rate_by_region", q={"metrics": ["loss_rate"], "group_by": ["player_match__region"]},
         sql=f"SELECT region AS player_match__region, {LOSSES}::DOUBLE/NULLIF({PICKS},0) AS loss_rate "
             f"FROM {PM} GROUP BY region"),
    dict(name="49_ranked_win_rate_by_region",
         q={"metrics": ["ranked_win_rate"], "group_by": ["player_match__region"]},
         sql=f"SELECT region AS player_match__region, "
             f"SUM(CASE WHEN lobby_type=7 AND win THEN 1 ELSE 0 END)::DOUBLE / "
             f"NULLIF(SUM(CASE WHEN lobby_type=7 THEN 1 ELSE 0 END),0) AS ranked_win_rate "
             f"FROM {PM} GROUP BY region"),
    dict(name="50_mid_lane_share_by_region",
         q={"metrics": ["mid_lane_share"], "group_by": ["player_match__region"]},
         sql=f"SELECT region AS player_match__region, "
             f"SUM(CASE WHEN lane_role=2 THEN 1 ELSE 0 END)::DOUBLE/NULLIF({PICKS},0) AS mid_lane_share "
             f"FROM {PM} GROUP BY region"),
]

assert len(CASES) == 50, len(CASES)
