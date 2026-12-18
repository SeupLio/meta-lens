"""BIRD/Spider-style execution accuracy evaluator for SQLite predictions."""
from __future__ import annotations

import argparse
import json
import math
import sqlite3
import time
from pathlib import Path

from bench.common import RunCard


def _norm(v):
    if isinstance(v, float):
        return None if math.isnan(v) else round(v, 10)
    return v


def execute(db: Path, sql: str, timeout: float = 30.0):
    con = sqlite3.connect(str(db), timeout=timeout)
    try:
        cur = con.execute(sql)
        cols = [d[0] for d in cur.description]
        rows = sorted((tuple(_norm(v) for v in row) for row in cur.fetchall()), key=repr)
        return cols, rows, None
    except Exception as e:  # noqa: BLE001
        return [], [], str(e)
    finally:
        con.close()


def _equal(a, b):
    ac, ar, ae = a
    bc, br, be = b
    if ae or be:
        return False
    if len(ar) != len(br):
        return False
    if not ar:
        return True
    # BIRD official EX compares ordered values; this adapter uses order-insensitive
    # multiset equality unless --ordered is added by the caller.
    return ar == br


def run(predictions: Path, dataset_root: Path, out_dir: Path | None = None) -> dict:
    card = RunCard("bird_exec", "T1", out_dir)
    card.dataset("predictions", predictions)
    items = [json.loads(line) for line in predictions.read_text(encoding="utf-8").splitlines() if line.strip()]
    correct = executed = 0
    details = []
    for item in items:
        db = dataset_root / item["db_id"] / f"{item['db_id']}.sqlite"
        t0 = time.perf_counter()
        pred = execute(db, item["sql"])
        gold = execute(db, item["gold_sql"])
        elapsed = (time.perf_counter() - t0) * 1000
        ok = _equal(pred, gold)
        executed += int(pred[2] is None)
        correct += int(ok)
        details.append({"question_id": item.get("question_id"), "db_id": item["db_id"], "correct": ok,
                        "pred_error": pred[2], "gold_error": gold[2], "elapsed_ms": elapsed,
                        "pred_rows": len(pred[1]), "gold_rows": len(gold[1])})
    card.metric("tasks", len(items))
    card.metric("executed", executed)
    card.metric("correct", correct)
    card.metric("execution_accuracy", correct / len(items) if items else None)
    card.note("Local dev evaluation only. BIRD test submission must use the official server and rules.")
    artifact = card.out_dir / "details.json"
    artifact.write_text(json.dumps(details, ensure_ascii=False, indent=2), encoding="utf-8")
    card.artifact(artifact)
    return card.finish()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--predictions", type=Path, required=True)
    ap.add_argument("--dataset-root", type=Path, required=True)
    ap.add_argument("--out", type=Path)
    args = ap.parse_args()
    print(json.dumps(run(args.predictions, args.dataset_root, args.out), ensure_ascii=False, indent=2))
