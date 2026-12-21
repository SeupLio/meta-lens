"""Deterministic NL->MetricQL dataset builder for the Meta-Lens semantic layer.

Generates questions from semantic-model metadata (metrics + dimension refs), compiles and
executes the gold MetricQuery on the sample DuckDB service layer, and splits train/eval
by held-out metrics AND different question phrasings. Decontamination reports 8-gram
overlap between train and eval questions.

This is a *project-internal* dataset (self-authored templates); it is process evidence
for the execution-feedback reward pipeline, not a public benchmark.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import random
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from semantic.compiler import MetricCompiler  # noqa: E402
from semantic.executor import DuckDBExecutor  # noqa: E402
from semantic.loader import load_domain  # noqa: E402
from semantic.schema import MetricQuery  # noqa: E402

WORD_RE = re.compile(r"[a-z0-9_]+|[\u4e00-\u9fff]")

DOMAIN_META = {
    "video": {
        "table": "lake.dwd.video_impression",
        "dims": [
            ("video_impression__tab", "Tab", [1, 2, 3]),
            ("video_impression__video_type", "视频类型", [0, 1, 2]),
            ("video_impression__upload_type", "上传类型", [0, 1]),
            ("video_impression__is_rand", "是否随机曝光", [True, False]),
            ("video_impression__user_active_degree", "用户活跃度", ["high", "medium", "low"]),
            ("video__duration_bucket", "视频时长分桶", ["<15s", "15-60s", "1-3min", ">3min"]),
        ],
        "time_ref": "video_impression__dt",
        "start": "2022-04-08",
        "end": "2022-04-11",
    },
    "game": {
        "table": "lake.dwd.dota_player_match",
        "dims": [
            ("player_match__region", "地区", ["CN", "SEA"]),
            ("player_match__lane_role", "分路", [1, 2, 3, 4]),
            ("player_match__party_size", "组队人数", [1, 3, 5]),
            ("player_match__game_mode", "游戏模式", [1, 22]),
            ("player_match__lobby_type", "房间类型", [0, 7]),
        ],
        "time_ref": "player_match__dt",
        "start": "2026-06-01",
        "end": "2026-06-02",
    },
}

TRAIN_TEMPLATES = {
    "overall": ["{md}是多少？", "请给出 {mn} 的数值。"],
    "by_dim": ["按{dd}分组，{md}分别是多少？", "各{dd}的 {mn} 是多少？"],
    "topk": ["{dd}中 {mn} 最高的前 {k} 个是哪些？"],
    "filter": ["只看{dd}为 {v} 的数据，{md}是多少？", "{dd}={v} 时，{mn} 等于多少？"],
    "time": ["{start} 到 {end} 期间按天统计 {mn} 的走势。", "统计 {start} 至 {end} 每日的 {md}。"],
}

EVAL_TEMPLATES = {
    "overall": ["能不能告诉我 {md}？", "查询 {mn}。"],
    "by_dim": ["按照{dd}拆开看，{md}各是多少？", "以{dd}为维度，求 {mn}。"],
    "topk": ["按 {mn} 降序排列，{dd} 的前 {k} 名是什么？"],
    "filter": ["限定{dd}等于 {v}，此时 {md} 为多少？", "在{dd}是 {v} 的记录里，计算 {mn}。"],
    "time": ["从 {start} 到 {end}，按日观察 {md}。", "{start} 至 {end} 每天 {mn} 分别是多少？"],
}


def _schema_catalog(graph) -> str:
    lines = []
    for name, metric in graph.metrics.items():
        if name.endswith("_dws") or metric.type in ("cumulative", "retention"):
            continue
        desc = (metric.description or "").strip()
        lines.append(f"- {name}: {desc}" if desc else f"- {name}")
    dim_lines = []
    for model in graph.models.values():
        for dim in model.dimensions:
            if dim.name == "dt":
                continue
            dim_lines.append(f"{model.name}__{dim.name}")
    return "可用指标：\n" + "\n".join(lines) + "\n可用维度引用：" + "、".join(dim_lines)


def system_prompt(domain: str, graph) -> str:
    return (
        "你是 Meta-Lens 指标语义层的查询助手。把用户问题转成 MetricQuery JSON 对象，只输出 JSON，不要解释。\n"
        "字段：metrics（指标名列表）、group_by（维度引用列表，格式 <model>__<dim>）、"
        "time（{dimension, grain, start, end}）、where（[{dim, op, value}]）、"
        "order_by（[{metric 或 dim, desc}]）、limit（整数）。\n"
        f"当前业务域：{domain}\n" + _schema_catalog(graph)
    )


def _metric_desc(metric) -> str:
    text = (metric.description or "").strip()
    if text:
        return text.split("（")[0].split(" = ")[0].strip()
    return metric.name


def build_examples(domain: str, graph, templates: dict[str, list[str]], metrics: list[str],
                   seed: int) -> list[dict[str, Any]]:
    meta = DOMAIN_META[domain]
    rng = random.Random(seed)
    examples: list[dict[str, Any]] = []
    for mname in metrics:
        metric = graph.metrics[mname]
        md = _metric_desc(metric)
        for dim_ref, dim_label, values in meta["dims"]:
            for tname in ("by_dim", "topk", "filter"):
                tmpl = rng.choice(templates[tname])
                if tname == "by_dim":
                    q = {"metrics": [mname], "group_by": [dim_ref]}
                    text = tmpl.format(md=md, mn=mname, dd=dim_label)
                elif tname == "topk":
                    k = rng.choice([3, 5, 10])
                    q = {"metrics": [mname], "group_by": [dim_ref],
                         "order_by": [{"metric": mname, "desc": True}], "limit": k}
                    text = tmpl.format(md=md, mn=mname, dd=dim_label, k=k)
                else:
                    v = rng.choice(values)
                    q = {"metrics": [mname], "where": [{"dim": dim_ref, "op": "eq", "value": v}]}
                    text = tmpl.format(md=md, mn=mname, dd=dim_label, v=v)
                examples.append({"domain": domain, "template": tname, "question": text, "query": q})
        # overall + time (once per metric)
        tmpl = rng.choice(templates["overall"])
        examples.append({
            "domain": domain, "template": "overall",
            "question": tmpl.format(md=md, mn=mname),
            "query": {"metrics": [mname]},
        })
        tmpl = rng.choice(templates["time"])
        start, end = meta["start"], meta["end"]
        examples.append({
            "domain": domain, "template": "time",
            "question": tmpl.format(md=md, mn=mname, start=start, end=end),
            "query": {
                "metrics": [mname],
                "group_by": [meta["time_ref"]],
                "time": {"dimension": meta["time_ref"], "grain": "day", "start": start, "end": end},
            },
        })
    return examples


def ngrams(text: str, n: int = 8) -> set[tuple[str, ...]]:
    words = WORD_RE.findall(text.lower())
    if len(words) < n:
        return {tuple(words)} if words else set()
    return {tuple(words[i:i + n]) for i in range(len(words) - n + 1)}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", default=str(ROOT / "data" / "nl2mql"))
    ap.add_argument("--db", default=str(ROOT / "data" / "sample" / "lake.duckdb"))
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--eval-metric-ratio", type=float, default=0.2)
    args = ap.parse_args()

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    rng = random.Random(args.seed)

    train_rows: list[dict[str, Any]] = []
    eval_rows: list[dict[str, Any]] = []
    adapter = _RewardAdapter(args.db)
    stats: dict[str, Any] = {"domains": {}, "filtered_compile_or_empty": 0}

    for domain in ("video", "game"):
        graph = load_domain(domain)
        metrics = [m for m, obj in graph.metrics.items()
                   if not m.endswith("_dws") and obj.type not in ("cumulative", "retention")]
        rng.shuffle(metrics)
        n_eval = max(1, int(len(metrics) * args.eval_metric_ratio))
        eval_metrics = sorted(metrics[:n_eval])
        train_metrics = sorted(metrics[n_eval:])
        sys_prompt = system_prompt(domain, graph)
        for split, metric_list, templates in (
            ("train", train_metrics, TRAIN_TEMPLATES),
            ("eval", eval_metrics, EVAL_TEMPLATES),
        ):
            raw = build_examples(domain, graph, templates, metric_list, args.seed + (1 if split == "eval" else 0))
            kept = 0
            for ex in raw:
                try:
                    mq = MetricQuery.model_validate(ex["query"])
                    sql = adapter.compile(mq)
                    rows = _jsonable(adapter.execute_sync(sql, limit=1000))
                except Exception:  # noqa: BLE001
                    stats["filtered_compile_or_empty"] += 1
                    continue
                if not rows:
                    stats["filtered_compile_or_empty"] += 1
                    continue
                row = {
                    "messages": [{"role": "system", "content": sys_prompt}, {"role": "user", "content": ex["question"]}],
                    "tools": [],
                    "target": "text",
                    "gold_text": json.dumps(ex["query"], ensure_ascii=False, separators=(",", ":")),
                    "gold_query": ex["query"],
                    "gold_rows": rows,
                    "domain": domain,
                    "template": ex["template"],
                    "source": "nl2mql_synthetic",
                }
                (train_rows if split == "train" else eval_rows).append(row)
                kept += 1
            stats["domains"].setdefault(domain, {})[split] = {"metrics": len(metric_list), "examples": kept}
    adapter.close()

    # decontamination: drop train questions sharing an 8-gram with any eval question
    eval_grams: set[tuple[str, ...]] = set()
    for row in eval_rows:
        eval_grams |= ngrams(row["messages"][-1]["content"])
    kept_train = []
    dropped = 0
    for row in train_rows:
        if ngrams(row["messages"][-1]["content"]) & eval_grams:
            dropped += 1
        else:
            kept_train.append(row)
    stats["decontamination"] = {
        "ngram": 8, "train_checked": len(train_rows), "train_dropped_overlap": dropped,
        "train_kept": len(kept_train), "eval_rows": len(eval_rows),
    }
    # sanity: gold output must receive full execution reward
    bad_gold = 0
    adapter = _RewardAdapter(args.db)
    from training.nl2mql.reward import reward as mql_reward
    for row in kept_train[:200] + eval_rows[:100]:
        out = mql_reward(row["gold_text"], row["gold_query"], row["gold_rows"], adapter)
        if out.reward < 1.1:
            bad_gold += 1
    adapter.close()
    stats["gold_reward_check"] = {"checked": min(200, len(kept_train)) + min(100, len(eval_rows)), "bad": bad_gold}

    # split GRPO prompts from the SFT train pool (held-out 300 rows)
    rng.shuffle(kept_train)
    grpo_prompts = kept_train[:300]
    sft_train = kept_train[300:]

    def dump(path: Path, rows: list[dict[str, Any]]) -> None:
        with path.open("w", encoding="utf-8") as fh:
            for row in rows:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    dump(out_dir / "train.jsonl", sft_train)
    dump(out_dir / "grpo_prompts.jsonl", grpo_prompts)
    dump(out_dir / "eval.jsonl", eval_rows)
    stats["sizes"] = {"sft_train": len(sft_train), "grpo_prompts": len(grpo_prompts), "eval": len(eval_rows)}
    stats["eval_metrics"] = sorted({r["gold_query"]["metrics"][0] for r in eval_rows})
    (out_dir / "decontamination.json").write_text(json.dumps(stats, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(stats, ensure_ascii=False))


def _jsonable(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for row in rows:
        item = {}
        for key, value in row.items():
            if isinstance(value, (dt.date, dt.datetime)):
                item[key] = value.isoformat()
            elif hasattr(value, "__float__") and not isinstance(value, (int, float, bool)):
                item[key] = float(value)
            else:
                item[key] = value
        out.append(item)
    return out


class _RewardAdapter:
    """Adapter matching training.nl2mql.reward's expected interface (compile + execute_sync)."""

    def __init__(self, db_path: str):
        self._executor = DuckDBExecutor(db_path, read_only=True)
        self._cache: dict[str, MetricCompiler] = {}
        self._metric_domain: dict[str, str] = {}
        for dom in ("video", "game"):
            for name in load_domain(dom).metrics:
                self._metric_domain.setdefault(name, dom)

    def _compiler_for(self, domain: str) -> MetricCompiler:
        if domain not in self._cache:
            self._cache[domain] = MetricCompiler(load_domain(domain))
        return self._cache[domain]

    def compile(self, q: MetricQuery) -> str:
        domain = next((self._metric_domain.get(m, "video") for m in q.metrics if m in self._metric_domain), "video")
        return self._compiler_for(domain).compile(q, dialect="duckdb")

    def execute_sync(self, sql: str, limit: int = 1000) -> list[dict[str, Any]]:
        return _jsonable(self._executor.execute(sql, limit=limit))

    def close(self) -> None:
        self._executor.close()


if __name__ == "__main__":
    main()
