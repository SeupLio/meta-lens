"""Execution-level column-lineage ground truth by data perturbation.

The truth is independent of SQL parsers: a source column is an ancestor of an
output column only when changing the source changes the executed result. Data
and control dependencies are approximated by comparing projected key sets:
changed keys => control dependency; same keys but changed values => data
dependency. Multiple deterministic perturbations are unioned.
"""
from __future__ import annotations

import argparse
import json
import math
import re
from pathlib import Path

import duckdb

from bench.common import RunCard
from lineage.extract import ColumnEdge, ColumnRef, column_lineage

QUERIES = [
    {
        "name": "projection",
        "sql": "SELECT match_id, win, kills FROM sample_player ORDER BY match_id",
        "keys": ["match_id", "win", "kills"],
    },
    {
        "name": "aggregate",
        "sql": "SELECT hero_id, SUM(kills) AS kills, AVG(deaths) AS deaths FROM sample_player GROUP BY hero_id ORDER BY hero_id",
        "keys": ["hero_id"],
    },
    {
        "name": "filter_control",
        "sql": "SELECT dt, region, COUNT(*) AS picks FROM sample_player WHERE lobby_type = 7 GROUP BY dt, region ORDER BY dt, region",
        "keys": ["dt", "region"],
    },
    {
        "name": "join_aggregate",
        "sql": """SELECT m.match_id, m.duration_s, COUNT(*) AS n
                  FROM sample_match m JOIN sample_player p ON m.match_id = p.match_id
                  WHERE p.lobby_type = 7 GROUP BY m.match_id, m.duration_s ORDER BY m.match_id""",
        "keys": ["match_id", "duration_s"],
    },
    {
        "name": "video_ratio_parts",
        "sql": """SELECT video_type, tag,
                         SUM(CASE WHEN is_click THEN 1 ELSE 0 END) AS clicks,
                         COUNT(*) AS impressions
                  FROM sample_video GROUP BY video_type, tag ORDER BY video_type, tag""",
        "keys": ["video_type", "tag"],
    },
]


def _norm(v):
    if isinstance(v, float):
        return None if math.isnan(v) else round(v, 10)
    return v


def _rows(con, sql):
    cur = con.execute(sql)
    cols = [d[0] for d in cur.description]
    rows = [tuple(_norm(x) for x in row) for row in cur.fetchall()]
    # SQL row order is not a data dependency unless explicitly projected.
    return cols, sorted(rows, key=repr)


def _signature(rows, cols, keys):
    idx = [cols.index(k) for k in keys]
    return sorted((tuple(row[i] for i in idx) for row in rows),
                  key=lambda row: tuple((value is not None, repr(value)) for value in row))


def _perturb_expr(col: str, typ: str, mode: int) -> str:
    if mode == 1:
        guard = "TRUE"
    else:
        guard = f"hash(CAST({col} AS VARCHAR)) % 2 = 0"
    if "INT" in typ or "DOUBLE" in typ or "DECIMAL" in typ or "HUGEINT" in typ or "FLOAT" in typ:
        body = f"CASE WHEN {col} IS NULL THEN NULL ELSE -{col} - 1 END"
    elif "BOOL" in typ:
        body = f"CASE WHEN {col} IS NULL THEN NULL ELSE NOT {col} END"
    elif "DATE" in typ or "TIMESTAMP" in typ:
        body = f"CASE WHEN {col} IS NULL THEN NULL ELSE {col} + INTERVAL '1' DAY END"
    else:
        body = f"CASE WHEN {col} IS NULL THEN NULL ELSE CAST({col} AS VARCHAR) || '__perturb' END"
    return f"CASE WHEN {guard} THEN {body} ELSE {col} END"


def _metrics(pred: set, truth: set) -> dict:
    tp = len(pred & truth)
    precision = tp / len(pred) if pred else 1.0
    recall = tp / len(truth) if truth else 1.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {"tp": tp, "fp": len(pred - truth), "fn": len(truth - pred),
            "precision": precision, "recall": recall, "f1": f1}


def run(db_path: Path, out_dir: Path | None = None) -> dict:
    card = RunCard("lineage_perturbation", "T2", out_dir)
    card.dataset("serving", db_path)
    con = duckdb.connect(str(db_path), read_only=True)
    con.execute("PRAGMA threads=8")
    # Deterministic real-data samples keep the experiment fast and reproducible.
    con.execute("CREATE TEMP VIEW sample_player AS SELECT * FROM lake.dwd.dota_player_match WHERE hash(match_id) % 100 = 0")
    con.execute("CREATE TEMP VIEW sample_match AS SELECT * FROM lake.dwd.dota_match WHERE hash(match_id) % 100 = 0")
    con.execute("CREATE TEMP VIEW sample_video AS SELECT * FROM lake.dwd.video_impression WHERE hash(video_id) % 100 = 0")
    for view in ("sample_player", "sample_match", "sample_video"):
        card.metric(f"{view}_rows", con.execute(f"SELECT COUNT(*) FROM {view}").fetchone()[0])

    details = []
    all_pred, all_data, all_control = set(), set(), set()
    for case in QUERIES:
        schema = {v: {r[0]: r[1] for r in con.execute(f"DESCRIBE {v}").fetchall()}
                  for v in ("sample_player", "sample_match", "sample_video")}
        base_cols, base_rows = _rows(con, case["sql"])
        base_keys = _signature(base_rows, base_cols, case["keys"])
        pred = {(e.src.table, e.src.column, e.dst.column)
                for e in column_lineage(case["sql"], "duckdb", schema, target="result")}
        data_truth, control_truth = set(), set()
        for table, columns in schema.items():
            for col, typ in columns.items():
                for mode in (1, 2):
                    pv = f"_p_{table}_{col}_{mode}"
                    expr = _perturb_expr(col, typ, mode)
                    con.execute(f"CREATE OR REPLACE TEMP VIEW {pv} AS SELECT * REPLACE ({expr} AS {col}) FROM {table}")
                    sql = re.sub(rf"\b{table}\b", pv, case["sql"])
                    try:
                        cols, rows = _rows(con, sql)
                    except Exception:
                        continue
                    if rows == base_rows:
                        continue
                    keys = _signature(rows, cols, case["keys"])
                    for out_col in base_cols:
                        edge = (table, col, out_col)
                        if keys != base_keys:
                            control_truth.add(edge)
                        else:
                            data_truth.add(edge)
        all_pred |= pred
        all_data |= data_truth
        all_control |= control_truth
        details.append({"query": case["name"], "sql": case["sql"], "baseline_rows": len(base_rows),
                        "predicted_edges": len(pred), "data_truth_edges": len(data_truth),
                        "control_truth_edges": len(control_truth),
                        "data": _metrics(pred, data_truth),
                        "control_truth_size": len(control_truth),
                        "false_positive_sample": [list(x) for x in sorted(pred - data_truth - control_truth)[:10]],
                        "false_negative_sample": [list(x) for x in sorted((data_truth | control_truth) - pred)[:10]]})
    combined_truth = all_data | all_control
    card.metric("queries", len(QUERIES))
    card.metric("combined_lineage", _metrics(all_pred, combined_truth))
    card.metric("data_dependency_truth_size", len(all_data))
    card.metric("control_dependency_truth_size", len(all_control))
    card.note("Parser currently emits data-flow edges only; control truth is reported separately and not credited as parser recall.")
    card.note("Ground truth uses deterministic real-data samples, not TPC-DS/BIRD; this run validates the perturbation method and implementation.")
    artifact = card.out_dir / "details.json"
    artifact.write_text(json.dumps(details, ensure_ascii=False, indent=2), encoding="utf-8")
    card.artifact(artifact)
    result = card.finish()
    con.close()
    return result


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", type=Path, default=Path("data/serving/serving.duckdb"))
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()
    print(json.dumps(run(args.db, args.out), ensure_ascii=False, indent=2))
