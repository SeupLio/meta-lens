"""黄金测试用的固定数据集（DuckDB，表名与语义模型完全一致）。

设计原则：
- 数据量小（4 场对局 / 40 行玩家对局），但覆盖了 2 天、2 个地区、4 个英雄、2 个补丁、4 个段位；
- 每个数字都能手算，期望值来自手写 SQL（见 cases.py），不由编译器生成；
- 表名与生产一致（lake.dwd.* / lake.dim.*），因此编译出的 SQL 可以原样执行。
"""
from __future__ import annotations

import datetime as dt

import duckdb

HEROES = [
    # hero_id, hero_name, primary_attr, attack_type, role
    (1, "Anti-Mage", "agi", "Melee", "carry"),
    (2, "Axe", "str", "Melee", "initiator"),
    (3, "Crystal Maiden", "int", "Ranged", "support"),
    (4, "Invoker", "int", "Ranged", "nuker"),
]

PATCHES = [
    # patch_key, patch_name, release_date
    ("7.38", "7.38 平衡性更新", dt.date(2026, 5, 20)),
    ("7.39", "7.39 平衡性更新", dt.date(2026, 6, 2)),
]

# match_id, dt, region, party_size, radiant_win, duration_s, game_mode, lobby_type, patch_key
MATCHES = [
    (1001, dt.date(2026, 6, 1), "CN", 1, True, 2400, 22, 7, "7.38"),
    (1002, dt.date(2026, 6, 1), "CN", 3, False, 3000, 22, 7, "7.38"),
    (1003, dt.date(2026, 6, 2), "SEA", 1, True, 1800, 1, 0, "7.39"),
    (1004, dt.date(2026, 6, 2), "SEA", 5, False, 3600, 22, 7, "7.39"),
]

# 账号分配：day1 用 1..20，day2 用 1..10（复访）+ 21..30 → 可验证留存与去重
ACCOUNTS = {
    1001: list(range(1, 11)),
    1002: list(range(11, 21)),
    1003: list(range(1, 11)),
    1004: list(range(21, 31)),
}


def build(con: duckdb.DuckDBPyConnection | None = None) -> duckdb.DuckDBPyConnection:
    con = con or duckdb.connect()
    con.execute("ATTACH ':memory:' AS lake")
    con.execute("CREATE SCHEMA IF NOT EXISTS lake.dwd")
    con.execute("CREATE SCHEMA IF NOT EXISTS lake.dim")

    con.execute("""
        CREATE OR REPLACE TABLE lake.dim.hero(
            hero_id INTEGER, hero_name VARCHAR, primary_attr VARCHAR, attack_type VARCHAR, role VARCHAR)
    """)
    con.executemany("INSERT INTO lake.dim.hero VALUES (?,?,?,?,?)", HEROES)

    con.execute("""
        CREATE OR REPLACE TABLE lake.dim.patch(
            patch_key VARCHAR, patch_name VARCHAR, release_date DATE)
    """)
    con.executemany("INSERT INTO lake.dim.patch VALUES (?,?,?)", PATCHES)

    con.execute("""
        CREATE OR REPLACE TABLE lake.dwd.dota_match(
            match_id BIGINT, dt DATE, region VARCHAR, party_size INTEGER, radiant_win BOOLEAN,
            duration_s INTEGER, game_mode INTEGER, lobby_type INTEGER, patch_key VARCHAR,
            start_time TIMESTAMP, n_players INTEGER)
    """)
    con.executemany(
        "INSERT INTO lake.dwd.dota_match VALUES (?,?,?,?,?,?,?,?,?,?,10)",
        [(m[0], m[1], m[2], m[3], m[4], m[5], m[6], m[7], m[8],
          dt.datetime.combine(m[1], dt.time(12, 0))) for m in MATCHES])

    con.execute("""
        CREATE OR REPLACE TABLE lake.dwd.dota_player_match(
            match_id BIGINT, account_id BIGINT, player_slot INTEGER, is_radiant BOOLEAN, win BOOLEAN,
            hero_id INTEGER, kills INTEGER, deaths INTEGER, assists INTEGER,
            gold_per_min INTEGER, xp_per_min INTEGER, last_hits INTEGER, denies INTEGER,
            hero_damage INTEGER, tower_damage INTEGER, hero_healing INTEGER, level INTEGER,
            rank_tier INTEGER, lane_role INTEGER, party_size INTEGER,
            region VARCHAR, patch_key VARCHAR, game_mode INTEGER, lobby_type INTEGER,
            duration_s INTEGER, start_time TIMESTAMP, dt DATE)
    """)
    rows = []
    for mid, d, region, party, radiant_win, dur, mode, lobby, patch in MATCHES:
        for slot, acc in enumerate(ACCOUNTS[mid]):
            is_radiant = slot < 5
            win = radiant_win if is_radiant else not radiant_win
            rows.append((mid, acc, slot, is_radiant, win, slot % 4 + 1,
                         slot * 2 + 1, slot, 10 - slot, 400 + slot * 10, 500 + slot * 10,
                         100 + slot * 5, slot, 10000 + slot * 100, 1000 + slot * 10, 500,
                         20 + slot % 5, 0, slot % 4 + 1, party,
                         region, patch, mode, lobby, dur,
                         dt.datetime.combine(d, dt.time(12, 0)), d))
    con.executemany("INSERT INTO lake.dwd.dota_player_match VALUES (" + ",".join(["?"] * 27) + ")", rows)
    return con


if __name__ == "__main__":
    c = build()
    print(c.execute("SELECT COUNT(*), COUNT(DISTINCT match_id), COUNT(DISTINCT account_id) "
                    "FROM lake.dwd.dota_player_match").fetchall())
