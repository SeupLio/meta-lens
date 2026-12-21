"""Mine hard GRPO prompts: keep prompts where the SFT model fails at least one rollout.

Uses the same verifiable reward as GRPO (training.toolcall.reward) and never touches
BFCL evaluation data. Output JSONL is consumed by ``training.toolcall.grpo --prompts``.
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
from training.toolcall.reward import toolcall_reward  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model-path", required=True)
    ap.add_argument("--adapter-path", default=None)
    ap.add_argument("--prompts", default=str(ROOT / "data" / "toolcall" / "grpo_prompts.jsonl"))
    ap.add_argument("--out", default=str(ROOT / "data" / "toolcall" / "grpo_hard.jsonl"))
    ap.add_argument("--samples", type=int, default=4)
    ap.add_argument("--batch-size", type=int, default=8)
    ap.add_argument("--max-new-tokens", type=int, default=160)
    ap.add_argument("--temperature", type=float, default=0.9)
    ap.add_argument("--top-p", type=float, default=0.95)
    ap.add_argument("--max-keep", type=int, default=0, help="最多保留多少条困难提示（0 表示全部）")
    ap.add_argument("--reward", choices=["toolcall", "metricql"], default="toolcall")
    ap.add_argument("--db", default=str(ROOT / "data" / "sample" / "lake.duckdb"))
    args = ap.parse_args()

    rows = [json.loads(line) for line in Path(args.prompts).read_text(encoding="utf-8").splitlines() if line.strip()]
    model = LocalModel(
        args.model_path, adapter_path=args.adapter_path,
        max_new_tokens=args.max_new_tokens, batch_size=args.batch_size, max_prompt_tokens=2048,
    )
    mql_adapter = None
    mql_reward = None
    if args.reward == "metricql":
        from training.nl2mql.dataset import _RewardAdapter
        from training.nl2mql.reward import reward as _mql_reward
        mql_adapter = _RewardAdapter(args.db)
        mql_reward = _mql_reward
    scored: list[dict[str, Any]] = []
    for start in range(0, len(rows), args.batch_size):
        chunk = rows[start:start + args.batch_size]
        prompts = [render_prompt(model.tokenizer, r["messages"], r["tools"] or None) for r in chunk]
        expanded = [p for p in prompts for _ in range(args.samples)]
        out = model.generate_batch(expanded, max_new_tokens=args.max_new_tokens,
                                   temperature=args.temperature, top_p=args.top_p)
        for i, row in enumerate(chunk):
            rewards = []
            for s in range(args.samples):
                text = out["texts"][i * args.samples + s]
                if args.reward == "metricql":
                    pred = text.strip()
                    if pred.startswith("```"):
                        pred = pred.strip("`")
                        pred = pred[pred.find("{"):] if "{" in pred else pred
                    out_r = mql_reward(pred, row["gold_query"], row["gold_rows"], mql_adapter, partial=True)
                    rewards.append(round(float(out_r.reward), 4))
                else:
                    r, _detail = toolcall_reward(text, row.get("gold_calls") or [], row.get("target", "call"))
                    rewards.append(round(float(r), 4))
            mean_r = sum(rewards) / len(rewards)
            scored.append({
                "row": row,
                "reward_mean": round(mean_r, 4),
                "reward_min": min(rewards),
                "reward_max": max(rewards),
                "n_fail": sum(1 for x in rewards if x < 1.1),
            })
        done = len(scored)
        if done % 64 < args.batch_size or done == len(rows):
            print(f"  scored {done}/{len(rows)}", flush=True)

    hard = [s for s in scored if s["n_fail"] > 0]
    hard.sort(key=lambda s: (s["reward_mean"], -s["n_fail"]))
    if args.max_keep > 0:
        hard = hard[:args.max_keep]
    out_path = Path(args.out)
    if not out_path.is_absolute():
        out_path = ROOT / out_path
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8") as fh:
        for item in hard:
            row = dict(item["row"])
            row["mine_reward_mean"] = item["reward_mean"]
            row["mine_n_fail"] = item["n_fail"]
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    summary = {
        "generated_at": dt.datetime.now(dt.UTC).isoformat(),
        "prompts": len(rows),
        "samples": args.samples,
        "temperature": args.temperature,
        "hard_prompts": len(hard),
        "scored_mean_reward": round(sum(s["reward_mean"] for s in scored) / max(1, len(scored)), 4),
        "hard_mean_reward": round(sum(s["reward_mean"] for s in hard) / max(1, len(hard)), 4) if hard else None,
        "out": str(out_path),
    }
    (out_path.with_suffix(".summary.json")).write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
