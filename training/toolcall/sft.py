"""LoRA SFT for tool calling on public data (ToolACE calls + When2Call no-call).

Runs on a single GPU with transformers + peft. The prompt is rendered with the
Qwen chat template (including the OpenAI-style tool schemas); loss is computed
only on the assistant completion (``<tool_call>`` JSON or plain text).

Example:
    python -m training.toolcall.sft --model-path /models/Qwen2.5-1.5B-Instruct \
        --data data/toolcall/sft_train.jsonl --out training/runs/toolcall_sft_qwen2.5_1.5b \
        --epochs 2 --limit 6000
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import random
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in __import__("sys").path:
    __import__("sys").path.insert(0, str(ROOT))

from agent.local_model import render_prompt  # noqa: E402

TARGET_MODULES = ["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"]


def assistant_text(tokenizer, row: dict[str, Any]) -> str:
    """Render the gold assistant turn for one training row."""
    if row["target"] == "call":
        calls = row["gold_calls"]
        assistant = {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"type": "function", "function": {"name": c["name"], "arguments": c["arguments"]}}
                for c in calls
            ],
        }
    elif row["target"] == "text":
        assistant = {"role": "assistant", "content": row["gold_text"]}
    else:
        assistant = {"role": "assistant", "content": row.get("gold_text") or "I cannot help with that."}
    try:
        full = tokenizer.apply_chat_template(
            row["messages"] + [assistant], tools=row["tools"] or None, tokenize=False, enable_thinking=False,
        )
    except Exception:  # noqa: BLE001
        full = tokenizer.apply_chat_template(
            row["messages"] + [assistant], tools=row["tools"] or None, tokenize=False,
        )
    prompt = render_prompt(tokenizer, row["messages"], row["tools"] or None)
    if not full.startswith(prompt):
        # Qwen template renders add_generation_prompt suffix; fall back to explicit slicing
        idx = full.find("<|im_start|>assistant")
        if idx < 0:
            return ""
        return full[idx + len("<|im_start|>assistant\n"):]
    return full[len(prompt):]


def encode_example(tokenizer, row: dict[str, Any], max_len: int) -> dict[str, Any] | None:
    prompt = render_prompt(tokenizer, row["messages"], row["tools"] or None)
    completion = assistant_text(tokenizer, row)
    if not completion:
        return None
    prompt_ids = tokenizer(prompt, add_special_tokens=False)["input_ids"]
    comp_ids = tokenizer(completion, add_special_tokens=False)["input_ids"]
    if len(prompt_ids) + len(comp_ids) > max_len:
        return None
    return {
        "input_ids": prompt_ids + comp_ids,
        "labels": [-100] * len(prompt_ids) + comp_ids,
        "prompt_len": len(prompt_ids),
        "source": row.get("source"),
        "target": row.get("target"),
    }


def make_batch(tokenizer, items: list[dict[str, Any]], pad_id: int) -> dict[str, Any]:
    import torch

    max_len = max(len(x["input_ids"]) for x in items)
    input_ids, labels, attn = [], [], []
    for x in items:
        pad = max_len - len(x["input_ids"])
        input_ids.append(x["input_ids"] + [pad_id] * pad)
        labels.append(x["labels"] + [-100] * pad)
        attn.append([1] * len(x["input_ids"]) + [0] * pad)
    return {
        "input_ids": torch.tensor(input_ids, dtype=torch.long),
        "labels": torch.tensor(labels, dtype=torch.long),
        "attention_mask": torch.tensor(attn, dtype=torch.long),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model-path", required=True)
    ap.add_argument("--data", default=str(ROOT / "data" / "toolcall" / "sft_train.jsonl"))
    ap.add_argument("--out", required=True)
    ap.add_argument("--epochs", type=float, default=2.0)
    ap.add_argument("--lr", type=float, default=1e-4)
    ap.add_argument("--lora-r", type=int, default=16)
    ap.add_argument("--lora-alpha", type=int, default=32)
    ap.add_argument("--lora-dropout", type=float, default=0.05)
    ap.add_argument("--batch-size", type=int, default=4)
    ap.add_argument("--grad-accum", type=int, default=2)
    ap.add_argument("--max-len", type=int, default=2048)
    ap.add_argument("--limit", type=int, default=0, help="只用前 N 条（0 表示全部）")
    ap.add_argument("--max-steps", type=int, default=0, help="限制优化步数（0 表示按 epoch）")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--log-every", type=int, default=10)
    ap.add_argument("--no-grad-checkpoint", action="store_true", help="关闭梯度检查点（显存足够时可关）")
    args = ap.parse_args()

    import torch
    from peft import LoraConfig, get_peft_model
    from transformers import AutoModelForCausalLM, AutoTokenizer

    random.seed(args.seed)
    torch.manual_seed(args.seed)
    device = "cuda"
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    started = time.time()

    tokenizer = AutoTokenizer.from_pretrained(args.model_path, trust_remote_code=True)
    if tokenizer.pad_token is None:
        tokenizer.pad_token = tokenizer.eos_token

    rows = [json.loads(line) for line in Path(args.data).read_text(encoding="utf-8").splitlines() if line.strip()]
    if args.limit > 0:
        rows = rows[:args.limit]
    encoded = [e for e in (encode_example(tokenizer, r, args.max_len) for r in rows) if e]
    skipped = len(rows) - len(encoded)
    print(json.dumps({"rows": len(rows), "encoded": len(encoded), "skipped_too_long": skipped}), flush=True)

    try:
        model = AutoModelForCausalLM.from_pretrained(
            args.model_path, dtype=torch.bfloat16, device_map=device, trust_remote_code=True,
        )
    except TypeError:
        model = AutoModelForCausalLM.from_pretrained(
            args.model_path, torch_dtype=torch.bfloat16, device_map=device, trust_remote_code=True,
        )
    model.config.use_cache = False
    lora = LoraConfig(
        r=args.lora_r, lora_alpha=args.lora_alpha, lora_dropout=args.lora_dropout,
        target_modules=TARGET_MODULES, task_type="CAUSAL_LM", bias="none",
    )
    model = get_peft_model(model, lora)
    if not args.no_grad_checkpoint:
        model.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": False})
        model.enable_input_require_grads()
    trainable = sum(p.numel() for p in model.parameters() if p.requires_grad)
    total_params = sum(p.numel() for p in model.parameters())
    print(json.dumps({"trainable_params": trainable, "total_params": total_params,
                      "trainable_ratio": round(trainable / total_params, 5)}), flush=True)

    steps_per_epoch = math.ceil(len(encoded) / (args.batch_size * args.grad_accum))
    total_steps = int(steps_per_epoch * args.epochs)
    if args.max_steps > 0:
        total_steps = min(total_steps, args.max_steps)
    warmup = max(1, int(total_steps * 0.03))
    optimizer = torch.optim.AdamW([p for p in model.parameters() if p.requires_grad], lr=args.lr, weight_decay=0.0)

    def lr_lambda(step: int) -> float:
        if step < warmup:
            return (step + 1) / warmup
        progress = (step - warmup) / max(1, total_steps - warmup)
        return 0.5 * (1 + math.cos(math.pi * min(1.0, progress)))

    scheduler = torch.optim.lr_scheduler.LambdaLR(optimizer, lr_lambda)
    rng = random.Random(args.seed)
    history: list[dict[str, Any]] = []
    step = 0
    model.train()
    optimizer.zero_grad(set_to_none=True)

    while step < total_steps:
        order = list(range(len(encoded)))
        rng.shuffle(order)
        batches = [order[i:i + args.batch_size] for i in range(0, len(order), args.batch_size)]
        for b_idx, batch_idx in enumerate(batches):
            if step >= total_steps:
                break
            items = [encoded[i] for i in batch_idx]
            batch = make_batch(tokenizer, items, tokenizer.pad_token_id)
            batch = {k: v.to(device) for k, v in batch.items()}
            with torch.amp.autocast("cuda", dtype=torch.bfloat16):
                out = model(**batch)
                loss = out.loss / args.grad_accum
            loss.backward()
            if (b_idx + 1) % args.grad_accum == 0 or b_idx == len(batches) - 1:
                torch.nn.utils.clip_grad_norm_([p for p in model.parameters() if p.requires_grad], 1.0)
                optimizer.step()
                scheduler.step()
                optimizer.zero_grad(set_to_none=True)
                step += 1
                if step % args.log_every == 0 or step == 1 or step == total_steps:
                    entry = {
                        "step": step,
                        "loss": round(float(loss.item() * args.grad_accum), 4),
                        "lr": round(float(scheduler.get_last_lr()[0]), 8),
                        "elapsed_s": round(time.time() - started, 1),
                    }
                    history.append(entry)
                    print(json.dumps(entry), flush=True)

    model.save_pretrained(out_dir)
    meta = {
        "task": "toolcall_sft",
        "generated_at": dt.datetime.now(dt.UTC).isoformat(),
        "base_model": Path(args.model_path).name,
        "adapter_dir": str(out_dir),
        "args": vars(args),
        "rows": len(rows),
        "encoded": len(encoded),
        "skipped_too_long": skipped,
        "trainable_params": trainable,
        "total_params": total_params,
        "steps": step,
        "elapsed_s": round(time.time() - started, 1),
        "history": history,
    }
    (out_dir / "training_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"saved": str(out_dir), "steps": step, "elapsed_s": meta["elapsed_s"]}), flush=True)


if __name__ == "__main__":
    main()
