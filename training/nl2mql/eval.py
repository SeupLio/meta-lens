"""Evaluate a local model/adapter on the NL->MetricQL eval set with execution-feedback reward.

Usage:
    python -m training.nl2mql.eval --model-path /models/Qwen3-8B \
        --adapter-path training/runs/nl2mql_sft_qwen3_8b --label qwen3_8b_sft \
        --out runs/nl2mql_eval_qwen3_8b_sft.json
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.local_model import LocalModel, render_prompt  # noqa: E402
from training.nl2mql.dataset import _RewardAdapter  # noqa: E402
from training.nl2mql.reward import reward as mql_reward  # noqa: E402


def extract_json(text: str) -> str:
    stripped = (text or "").strip()
    if stripped.startswith("```"):
        stripped = stripped.strip("`")
        stripped = stripped.replace("json\n", "", 1)
    start = stripped.find("{")
    if start < 0:
        return stripped
    depth, in_str, esc = 0, False, False
    for i in range(start, len(stripped)):
        ch = stripped[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return stripped[start:i + 1]
    return stripped[start:]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model-path", required=True)
    ap.add_argument("--adapter-path", default=None)
    ap.add_argument("--data", default=str(ROOT / "data" / "nl2mql" / "eval.jsonl"))
    ap.add_argument("--db", default=str(ROOT / "data" / "sample" / "lake.duckdb"))
    ap.add_argument("--label", default="base")
    ap.add_argument("--batch-size", type=int, default=8)
    ap.add_argument("--max-new-tokens", type=int, default=192)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--out", default=str(ROOT / "runs" / "nl2mql_eval.json"))
    args = ap.parse_args()

    rows = [json.loads(line) for line in Path(args.data).read_text(encoding="utf-8").splitlines() if line.strip()]
    if args.limit > 0:
        rows = rows[:args.limit]
    model = LocalModel(
        args.model_path, adapter_path=args.adapter_path,
        max_new_tokens=args.max_new_tokens, batch_size=args.batch_size, max_prompt_tokens=2048,
    )
    adapter = _RewardAdapter(args.db)
    details: list[dict[str, Any]] = []
    for start in range(0, len(rows), args.batch_size):
        chunk = rows[start:start + args.batch_size]
        prompts = [render_prompt(model.tokenizer, r["messages"], None) for r in chunk]
        out = model.generate_batch(prompts, max_new_tokens=args.max_new_tokens)
        for i, row in enumerate(chunk):
            text = out["texts"][i]
            pred = extract_json(text)
            result = mql_reward(pred, row["gold_query"], row["gold_rows"], adapter, partial=True)
            exact = result.reward >= 1.1
            details.append({
                "question": row["messages"][-1]["content"],
                "domain": row.get("domain"),
                "template": row.get("template"),
                "gold": row["gold_text"],
                "raw": text[:400],
                "pred": pred[:400],
                "reward": round(float(result.reward), 4),
                "exact": exact,
                "error_type": result.error_type or ("" if exact else "partial"),
            })
        done = len(details)
        if done % 32 < args.batch_size or done == len(rows):
            print(f"  {args.label}: {done}/{len(rows)}", flush=True)
    adapter.close()

    n = len(details)
    exact_n = sum(1 for d in details if d["exact"])
    errors: dict[str, int] = {}
    for d in details:
        if not d["exact"]:
            errors[d["error_type"] or "other"] = errors.get(d["error_type"] or "other", 0) + 1
    by_domain: dict[str, dict[str, Any]] = {}
    by_template: dict[str, dict[str, Any]] = {}
    for d in details:
        for bucket, key in ((by_domain, d["domain"]), (by_template, d["template"])):
            cell = bucket.setdefault(key, {"total": 0, "exact": 0})
            cell["total"] += 1
            cell["exact"] += int(d["exact"])
    for bucket in (by_domain, by_template):
        for cell in bucket.values():
            cell["exact_rate"] = round(cell["exact"] / max(1, cell["total"]), 4)
    result = {
        "generated_at": dt.datetime.now(dt.UTC).isoformat(),
        "benchmark": "Meta-Lens NL->MetricQL execution-match (project-internal synthetic eval set)",
        "note": "Self-authored templates + held-out metrics; process evidence, not a public benchmark.",
        "label": args.label,
        "model_path": Path(args.model_path).name,
        "adapter_path": Path(args.adapter_path).name if args.adapter_path else None,
        "total": n,
        "exact": exact_n,
        "exact_rate": round(exact_n / max(1, n), 4),
        "avg_reward": round(sum(d["reward"] for d in details) / max(1, n), 4),
        "errors": dict(sorted(errors.items(), key=lambda kv: -kv[1])),
        "by_domain": by_domain,
        "by_template": by_template,
        "details": details,
    }
    out_path = Path(args.out)
    if not out_path.is_absolute():
        out_path = ROOT / out_path
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: result[k] for k in ("label", "total", "exact", "exact_rate", "avg_reward", "errors")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
