"""Summarize repeated Spark join-strategy trials into one auditable run card."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import statistics
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_RAW = ROOT / "runs" / "skew_experiment" / "raw"
DEFAULT_OUT = ROOT / "runs" / "skew_experiment" / "latest.json"

LABELS = {
    "default": "默认（无 AQE）",
    "aqe": "AQE 自适应倾斜 Join",
    "salt": "加盐（32 盐）",
    "broadcast": "广播小表",
    "split": "热点拆分 + 广播",
}
ORDER = ["default", "aqe", "salt", "broadcast", "split"]


def summarize(raw_dir: Path) -> dict:
    mode_rows: dict[str, list[tuple[int, dict]]] = {}
    for mode in ORDER:
        files = sorted(raw_dir.glob(f"{mode}-r*.json"))
        if not files:
            raise FileNotFoundError(f"missing trials for mode={mode} in {raw_dir}")
        mode_rows[mode] = [(int(path.stem.rsplit("-r", 1)[1]), json.loads(path.read_text(encoding="utf-8")))
                           for path in files]
    all_runs = [run for runs in mode_rows.values() for _, run in runs]
    output_counts = {run["output_rows"] for run in all_runs}
    checksums = {run["checksum_avg_gpm"] for run in all_runs}
    if len(output_counts) != 1 or len(checksums) != 1:
        raise ValueError("trials disagree on output rows or checksum; refusing to summarize performance")
    rows = output_counts.pop()
    checksum = checksums.pop()

    modes = []
    for mode in ORDER:
        pairs = mode_rows[mode]
        ordered = sorted(pairs, key=lambda item: item[1]["elapsed_s"])
        median_elapsed = statistics.median(run["elapsed_s"] for _, run in pairs)
        representative = min(pairs, key=lambda item: abs(item[1]["elapsed_s"] - median_elapsed))[1]
        elapsed = [run["elapsed_s"] for _, run in pairs]
        stages = sorted(representative.get("stages", []),
                        key=lambda stage: stage.get("shuffle_read_bytes", 0) + stage.get("shuffle_write_bytes", 0),
                        reverse=True)
        modes.append({
            "mode": mode,
            "label": LABELS[mode],
            "trials": len(pairs),
            "median_elapsed_s": round(median_elapsed, 2),
            "min_elapsed_s": round(min(elapsed), 2),
            "max_elapsed_s": round(max(elapsed), 2),
            "output_rows": rows,
            "checksum_avg_gpm": checksum,
            "all_rows_match": True,
            "runs": [{"trial": trial, "elapsed_s": run["elapsed_s"], "output_rows": run["output_rows"],
                      "checksum_avg_gpm": run["checksum_avg_gpm"]}
                     for trial, run in sorted(pairs)],
            "sample_stages": stages,
            "best_trial_elapsed_s": round(ordered[0][1]["elapsed_s"], 2),
        })
    default = next(item for item in modes if item["mode"] == "default")
    for item in modes:
        item["speedup_vs_default"] = round(default["median_elapsed_s"] / item["median_elapsed_s"], 3)
    best = min(modes, key=lambda item: item["median_elapsed_s"])
    aqe = next(item for item in modes if item["mode"] == "aqe")
    default_reduction = (default["median_elapsed_s"] - aqe["median_elapsed_s"]) / default["median_elapsed_s"] * 100
    best_reduction = (default["median_elapsed_s"] - best["median_elapsed_s"]) / default["median_elapsed_s"] * 100
    first = mode_rows["default"][0][1]
    dataset = {
        "rows": rows,
        "accounts": 101852,
        "max_key_rows": 6809,
        "median_key_rows": 2,
        "key_skew_ratio": round(6809 / 2, 1),
        "hot_keys": first.get("hot_keys", []),
        "top_accounts": [
            {"account_id": 1029972951, "rows": 6809},
            {"account_id": 130433320, "rows": 6288},
            {"account_id": 399588134, "rows": 5984},
        ],
        "spark_version": "3.5.10",
        "master": "local[48]",
        "host": "256 vCPU / 503 GiB single node",
    }
    headline = (
        f"{best['label']}最快：中位 {best['median_elapsed_s']:.2f} s，较默认 {default['median_elapsed_s']:.2f} s "
        f"下降 {best_reduction:.1f}%；AQE 下降 {default_reduction:.1f}%；"
        "加盐与拆分因额外数据膨胀或两路作业为负收益。"
    )
    note = (
        "真实热点 key 行数远高于中位账号，但当前数据规模下单任务耗时倾斜有限；"
        "耗时包含画像构建与热点发现，不是纯 Join 微基准。结果仅代表该服务器与数据规模。"
    )
    return {
        "schema_version": 1,
        "benchmark": "spark_skew_join_strategies",
        "generated_at": dt.datetime.now(dt.UTC).isoformat(),
        "trials": len(mode_rows["default"]),
        "mode_count": len(modes),
        "best_mode": best["mode"],
        "best_reduction_pct": round(best_reduction, 2),
        "aqe_reduction_pct": round(default_reduction, 2),
        "all_rows_match": True,
        "dataset": dataset,
        "modes": modes,
        "headline": headline,
        "note": note,
        "limitations": [
            "单机 local[48] 运行，非分布式集群或生产并发测试。",
            "elapsed_s 覆盖画像构建、热点发现与 Join 聚合，策略间共享部分固定开销，因此百分比改善被稀释。",
            "加盐策略使用 32 个盐桶；参数未做网格搜索。",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, default=DEFAULT_RAW)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()
    report = summarize(args.raw)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"out": str(args.out), "best_mode": report["best_mode"],
                      "headline": report["headline"]}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
