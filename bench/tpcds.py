"""TPC-DS Spark runner: correctness first, then timing and core-hours."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import statistics
import time
from pathlib import Path

from bench.common import RunCard


def _hash_rows(rows) -> str:
    h = hashlib.sha256()
    for row in rows:
        h.update(repr(tuple(row)).encode("utf-8"))
        h.update(b"\n")
    return h.hexdigest()


def run(query_dir: Path, out_dir: Path | None = None, repeats: int = 3, warmup: int = 1,
        reference_hashes: Path | None = None, master: str = "local[8]") -> dict:
    from common.spark import get_spark

    card = RunCard("tpcds", "T1", out_dir)
    queries = sorted(query_dir.glob("query*.sql"))
    if len(queries) != 99:
        raise ValueError(f"expected 99 TPC-DS queries, found {len(queries)} in {query_dir}")
    for q in queries:
        card.dataset(q.stem, q)
    refs = json.loads(reference_hashes.read_text(encoding="utf-8")) if reference_hashes else {}
    spark = get_spark("tpcds-bench", extra={"spark.sql.shuffle.partitions": "32"}, master=master)
    per_query, artifacts = [], []
    try:
        for qpath in queries:
            sql = qpath.read_text(encoding="utf-8")
            hashes, timings = [], []
            for _ in range(warmup):
                spark.sql(sql).count()
            for _ in range(repeats):
                t0 = time.perf_counter()
                result = spark.sql(sql)
                rows = result.collect()
                timings.append(time.perf_counter() - t0)
                hashes.append(_hash_rows(rows))
            stable = len(set(hashes)) == 1
            reference_ok = qpath.stem not in refs or refs[qpath.stem] == hashes[0]
            item = {"query": qpath.stem, "median_seconds": statistics.median(timings),
                    "runs_seconds": timings, "result_hash": hashes[0], "stable": stable,
                    "reference_ok": reference_ok, "rows": len(rows)}
            per_query.append(item)
            artifacts.append(item)
        total = sum(q["median_seconds"] for q in per_query)
        geo = math.exp(statistics.mean(math.log(q["median_seconds"]) for q in per_query))
        card.metric("queries", len(per_query))
        card.metric("total_seconds", total)
        card.metric("geometric_mean_seconds", geo)
        card.metric("core_hours", total * int(re.search(r"\[(\d+)\]", master).group(1)) / 3600 if "[" in master else None)
        card.metric("all_results_stable", all(q["stable"] for q in per_query))
        card.metric("all_references_match", all(q["reference_ok"] for q in per_query))
        card.note("Cold start is reported separately by the warm-up count; timings exclude warm-up runs.")
    finally:
        spark.stop()
    artifact = card.out_dir / "queries.json"
    artifact.write_text(json.dumps(artifacts, ensure_ascii=False, indent=2), encoding="utf-8")
    card.artifact(artifact)
    return card.finish()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--query-dir", type=Path, required=True)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--warmup", type=int, default=1)
    ap.add_argument("--reference-hashes", type=Path)
    ap.add_argument("--master", default="local[8]")
    args = ap.parse_args()
    print(json.dumps(run(args.query_dir, args.out, args.repeats, args.warmup, args.reference_hashes, args.master),
                     ensure_ascii=False, indent=2))
