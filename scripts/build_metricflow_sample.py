"""Build the deterministic dual-domain sample used by the MetricFlow differential.

The sample is intentionally small and fully archived so the external-reference
experiment can be reproduced without the production Parquet dataset. It is not
used to claim production-scale performance.
"""
from __future__ import annotations

import hashlib
import json
import random
from datetime import date, timedelta
from pathlib import Path

import duckdb

from semantic.tests.fixtures import dataset

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "sample" / "lake.duckdb"
MANIFEST = ROOT / "data" / "sample" / "metricflow-sample.json"


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def build() -> dict:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.unlink(missing_ok=True)
    con = duckdb.connect(str(OUT))
    con.execute("CREATE SCHEMA IF NOT EXISTS dwd")
    con.execute("CREATE SCHEMA IF NOT EXISTS dim")
    con.execute("CREATE SCHEMA IF NOT EXISTS dws")
    # MetricFlow requires a time spine even for non-cumulative metrics.
    con.execute("""
        CREATE TABLE dwd.time_spine AS
        SELECT CAST(date_day AS DATE) AS date_day
        FROM generate_series(DATE '2020-01-01', DATE '2030-12-31', INTERVAL 1 DAY) AS t(date_day)
    """)

    src = dataset.build()
    game_tables = {
        "lake.dim.hero": "dim.hero",
        "lake.dim.patch": "dim.patch",
        "lake.dwd.dota_match": "dwd.dota_match",
        "lake.dwd.dota_player_match": "dwd.dota_player_match",
    }
    for source, target in game_tables.items():
        frame = src.execute(f"SELECT * FROM {source}").df()
        con.register("_sample_frame", frame)
        con.execute(f"CREATE TABLE {target} AS SELECT * FROM _sample_frame")
        con.unregister("_sample_frame")
    src.close()

    con.execute("""
        CREATE TABLE dim.video(
            video_id INTEGER,
            video_type_name VARCHAR,
            upload_type_name VARCHAR,
            tag_name VARCHAR,
            duration_bucket VARCHAR
        )
    """)
    videos = [
        (i, f"type_{i % 3}", f"upload_{i % 2}", f"tag_{i % 4}",
         "<15s" if i % 4 == 0 else "15-60s" if i % 4 == 1 else "1-3min" if i % 4 == 2 else ">3min")
        for i in range(1, 21)
    ]
    con.executemany("INSERT INTO dim.video VALUES (?,?,?,?,?)", videos)

    con.execute("""
        CREATE TABLE dim.user(
            user_id INTEGER,
            user_active_degree VARCHAR,
            is_live_streamer BOOLEAN,
            register_days_range VARCHAR,
            fans_user_num_range VARCHAR
        )
    """)
    users = [
        (i, "high" if i % 3 == 0 else "medium" if i % 3 == 1 else "low",
         i % 11 == 0, "0-7" if i % 2 == 0 else "8-30", "0-100" if i % 4 else "100-1000")
        for i in range(1, 51)
    ]
    con.executemany("INSERT INTO dim.user VALUES (?,?,?,?,?)", users)

    con.execute("""
        CREATE TABLE dwd.video_impression(
            user_id INTEGER,
            video_id INTEGER,
            author_id INTEGER,
            dt DATE,
            hour INTEGER,
            tab INTEGER,
            video_type INTEGER,
            upload_type INTEGER,
            tag VARCHAR,
            is_rand BOOLEAN,
            user_active_degree VARCHAR,
            is_click BOOLEAN,
            play_time_ms INTEGER,
            long_view BOOLEAN,
            is_like BOOLEAN,
            is_comment BOOLEAN,
            is_follow BOOLEAN,
            is_forward BOOLEAN,
            is_hate BOOLEAN,
            duration_ms INTEGER
        )
    """)
    rng = random.Random(20261214)
    start = date(2022, 4, 8)
    rows = []
    for i in range(1200):
        user_id = rng.randint(1, 50)
        video_id = rng.randint(1, 20)
        duration_ms = rng.choice([8000, 12000, 20000, 35000, 60000, 90000])
        play_time_ms = rng.randint(0, duration_ms + 5000)
        click = rng.random() < 0.38
        rows.append((
            user_id, video_id, video_id, start + timedelta(days=i % 5), rng.randint(0, 23),
            rng.randint(1, 10), video_id % 3, video_id % 2, f"tag_{video_id % 4}",
            rng.random() < 0.12, "high" if user_id % 3 == 0 else "medium" if user_id % 3 == 1 else "low",
            click, play_time_ms, play_time_ms >= duration_ms,
            click and rng.random() < 0.1, click and rng.random() < 0.03,
            click and rng.random() < 0.04, click and rng.random() < 0.02,
            click and rng.random() < 0.01, duration_ms,
        ))
    con.executemany("INSERT INTO dwd.video_impression VALUES (" + ",".join(["?"] * 20) + ")", rows)

    con.execute("""
        CREATE TABLE dws.video_daily AS
        SELECT video_id, dt,
               COUNT(*) AS impressions,
               SUM(CASE WHEN is_click THEN 1 ELSE 0 END) AS clicks,
               SUM(CASE WHEN play_time_ms > 0 THEN 1 ELSE 0 END) AS plays,
               SUM(CASE WHEN long_view THEN 1 ELSE 0 END) AS long_views,
               SUM(CASE WHEN is_like THEN 1 ELSE 0 END) AS likes,
               SUM(CASE WHEN is_comment THEN 1 ELSE 0 END) AS comments,
               SUM(CASE WHEN is_follow THEN 1 ELSE 0 END) AS follows,
               SUM(CASE WHEN is_hate THEN 1 ELSE 0 END) AS hates,
               SUM(play_time_ms) AS play_time_ms,
               SUM(duration_ms) AS duration_ms,
               COUNT(DISTINCT user_id) AS users
        FROM dwd.video_impression
        GROUP BY video_id, dt
    """)

    counts = {}
    for table in ("dwd.dota_player_match", "dwd.dota_match", "dim.hero", "dim.patch",
                  "dwd.video_impression", "dim.video", "dim.user", "dws.video_daily", "dwd.time_spine"):
        counts[table] = con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    con.close()

    manifest = {
        "purpose": "deterministic dual-domain sample for real MetricFlow SQL differential",
        "seed": 20261214,
        "database": OUT.name,
        "sha256": _sha256(OUT),
        "row_counts": counts,
        "note": "Sample-level correctness experiment; not production-scale performance evidence.",
    }
    MANIFEST.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return manifest


if __name__ == "__main__":
    print(json.dumps(build(), ensure_ascii=False, indent=2))
