"""GRPO with verifiable tool-call rewards on top of an SFT LoRA adapter.

Policy = base model + SFT adapter (merged) + a fresh LoRA adapter.
Reference = the merged SFT model (policy with adapter disabled).
Reward = ``training.toolcall.reward.toolcall_reward`` (format + exact/partial
call matching + no-call correctness), no LLM judge.

Example:
    python -m training.toolcall.grpo --model-path /models/Qwen2.5-1.5B-Instruct \
        --sft-adapter training/runs/toolcall_sft_qwen2.5_1.5b \
        --prompts data/toolcall/grpo_prompts.jsonl --out training/runs/toolcall_grpo_qwen2.5_1.5b \
        --steps 40 --prompts-per-step 4 --group-size 6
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
from training.toolcall.reward import toolcall_reward  # noqa: E402

MQL_ADAPTER = None
MQL_REWARD = None

TARGET_MODULES = ["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"]


def completion_logprobs(model, input_ids, attention_mask, labels_mask):
    """Per-token logprobs and mask for completion positions (B, T-1)."""
    import torch

    out = model(input_ids=input_ids, attention_mask=attention_mask, use_cache=False)
    logits = out.logits[:, :-1, :].float()
    targets = input_ids[:, 1:]
    logp_all = torch.log_softmax(logits, dim=-1)
    token_logp = logp_all.gather(-1, targets.unsqueeze(-1)).squeeze(-1)
    # label_mask marks completion token positions in input_ids; the prediction for
    # position t+1 comes from logits at t, so the target mask is label_mask[:, 1:].
    mask = labels_mask[:, 1:].bool()
    return token_logp, mask


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model-path", required=True)
    ap.add_argument("--sft-adapter", default=None)
    ap.add_argument("--prompts", default=str(ROOT / "data" / "toolcall" / "grpo_prompts.jsonl"))
    ap.add_argument("--out", required=True)
    ap.add_argument("--steps", type=int, default=40)
    ap.add_argument("--prompts-per-step", type=int, default=4)
    ap.add_argument("--group-size", type=int, default=6)
    ap.add_argument("--max-new-tokens", type=int, default=192)
    ap.add_argument("--max-prompt-tokens", type=int, default=2048)
    ap.add_argument("--lr", type=float, default=5e-5)
    ap.add_argument("--kl-beta", type=float, default=0.02)
    ap.add_argument("--clip-eps", type=float, default=0.2)
    ap.add_argument("--temperature", type=float, default=0.9)
    ap.add_argument("--top-p", type=float, default=0.95)
    ap.add_argument("--lora-r", type=int, default=16)
    ap.add_argument("--lora-alpha", type=int, default=32)
    ap.add_argument("--lora-dropout", type=float, default=0.0)
    ap.add_argument("--micro-batch", type=int, default=2)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--log-every", type=int, default=1)
    ap.add_argument("--reward", choices=["toolcall", "metricql"], default="toolcall",
                    help="toolcall: 工具调用匹配奖励；metricql: 项目语义层执行反馈奖励 training/nl2mql/reward.py")
    ap.add_argument("--db", default=str(ROOT / "data" / "sample" / "lake.duckdb"))
    args = ap.parse_args()

    import torch
    from peft import LoraConfig, PeftModel, get_peft_model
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
    tokenizer.padding_side = "left"

    try:
        model = AutoModelForCausalLM.from_pretrained(
            args.model_path, dtype=torch.bfloat16, device_map=device, trust_remote_code=True,
        )
    except TypeError:
        model = AutoModelForCausalLM.from_pretrained(
            args.model_path, torch_dtype=torch.bfloat16, device_map=device, trust_remote_code=True,
        )
    if args.sft_adapter:
        model = PeftModel.from_pretrained(model, args.sft_adapter)
        model = model.merge_and_unload()
        print(json.dumps({"merged_sft_adapter": Path(args.sft_adapter).name}), flush=True)
    model.config.use_cache = True
    policy = get_peft_model(model, LoraConfig(
        r=args.lora_r, lora_alpha=args.lora_alpha, lora_dropout=args.lora_dropout,
        target_modules=TARGET_MODULES, task_type="CAUSAL_LM", bias="none",
    ))
    trainable = [p for p in policy.parameters() if p.requires_grad]
    print(json.dumps({"trainable_params": sum(p.numel() for p in trainable)}), flush=True)

    rows = [json.loads(line) for line in Path(args.prompts).read_text(encoding="utf-8").splitlines() if line.strip()]
    rng = random.Random(args.seed)
    order = list(range(len(rows)))
    rng.shuffle(order)

    optimizer = torch.optim.AdamW(trainable, lr=args.lr, weight_decay=0.0)
    warmup = max(1, int(args.steps * 0.05))
    total_steps = args.steps

    def lr_lambda(step: int) -> float:
        if step < warmup:
            return (step + 1) / warmup
        progress = (step - warmup) / max(1, total_steps - warmup)
        return 0.5 * (1 + math.cos(math.pi * min(1.0, progress)))

    scheduler = torch.optim.lr_scheduler.LambdaLR(optimizer, lr_lambda)
    history: list[dict[str, Any]] = []
    cursor = 0
    for step in range(total_steps):
        t0 = time.time()
        batch_rows = []
        for _ in range(args.prompts_per_step):
            if cursor >= len(order):
                rng.shuffle(order)
                cursor = 0
            batch_rows.append(rows[order[cursor]])
            cursor += 1
        prompts = [render_prompt(tokenizer, r["messages"], r["tools"] or None) for r in batch_rows]
        expanded = []
        for i, p in enumerate(prompts):
            expanded.extend([(i, p)] * args.group_size)

        policy.eval()
        policy.config.use_cache = True
        enc = tokenizer(
            [p for _, p in expanded], return_tensors="pt", padding=True, truncation=True,
            max_length=args.max_prompt_tokens, add_special_tokens=False,
        )
        enc = {k: v.to(device) for k, v in enc.items()}
        prompt_len = int(enc["input_ids"].shape[1])
        with torch.no_grad():
            gen = policy.generate(
                **enc, max_new_tokens=args.max_new_tokens, do_sample=True,
                temperature=args.temperature, top_p=args.top_p,
                pad_token_id=tokenizer.pad_token_id, eos_token_id=tokenizer.eos_token_id,
            )
        gen_ids = gen[:, prompt_len:]

        rewards: list[float] = []
        outcomes: list[str] = []
        details: list[dict[str, Any]] = []
        prompt_lens: list[int] = []
        comp_lens: list[int] = []
        completions: list[list[int]] = []
        for k, (row_idx, _prompt) in enumerate(expanded):
            ids = gen_ids[k].tolist()
            eos = tokenizer.eos_token_id
            if eos in ids:
                ids = ids[:ids.index(eos) + 1]
            ids = [t for t in ids if t != tokenizer.pad_token_id or t == eos]
            if not ids:
                ids = [eos]
            text = tokenizer.decode(ids, skip_special_tokens=True)
            row = batch_rows[row_idx]
            if args.reward == "metricql":
                global MQL_ADAPTER, MQL_REWARD
                if MQL_ADAPTER is None:
                    from training.nl2mql.dataset import _RewardAdapter
                    from training.nl2mql.reward import reward as mql_reward
                    MQL_ADAPTER = _RewardAdapter(args.db)
                    MQL_REWARD = mql_reward
                mql_text = text.strip()
                if mql_text.startswith("```"):
                    mql_text = mql_text.strip("`")
                    mql_text = mql_text[mql_text.find("{"):] if "{" in mql_text else mql_text
                out = MQL_REWARD(mql_text, row["gold_query"], row["gold_rows"], MQL_ADAPTER, partial=True)
                r = float(out.reward)
                detail = {"outcome": "exact" if r >= 1.1 else (out.error_type or "partial"), "error_type": out.error_type}
            else:
                r, detail = toolcall_reward(text, row.get("gold_calls") or [], row.get("target", "call"))
            rewards.append(r)
            outcomes.append(detail.get("outcome", ""))
            details.append(detail)
            plen = int(enc["attention_mask"][k].sum().item())
            prompt_lens.append(plen)
            completions.append(ids)
            comp_lens.append(len(ids))

        # group-normalised advantages
        advantages: list[float] = []
        for g in range(args.prompts_per_step):
            group = rewards[g * args.group_size:(g + 1) * args.group_size]
            mean = sum(group) / len(group)
            var = sum((x - mean) ** 2 for x in group) / len(group)
            std = math.sqrt(var) + 1e-4
            advantages.extend([(x - mean) / std for x in group])

        # build tensors for the batch (left-padded prompts + completions)
        max_p = max(prompt_lens)
        max_c = max(comp_lens)
        max_t = max_p + max_c
        input_ids = torch.full((len(expanded), max_t), tokenizer.pad_token_id, dtype=torch.long)
        attn = torch.zeros((len(expanded), max_t), dtype=torch.long)
        label_mask = torch.zeros((len(expanded), max_t), dtype=torch.long)
        for k in range(len(expanded)):
            p_ids = enc["input_ids"][k][enc["attention_mask"][k].bool()].tolist()
            c_ids = completions[k]
            seq = p_ids + c_ids
            input_ids[k, max_t - len(seq):] = torch.tensor(seq, dtype=torch.long)
            attn[k, max_t - len(seq):] = 1
            label_mask[k, max_t - len(c_ids):] = 1
            prompt_lens[k] = len(p_ids)
        input_ids = input_ids.to(device)
        attn = attn.to(device)
        label_mask = label_mask.to(device)

        policy.train()
        policy.config.use_cache = False
        optimizer.zero_grad(set_to_none=True)
        total_tokens = 0
        loss_sum = 0.0
        kl_sum = 0.0
        n_micro = math.ceil(len(expanded) / args.micro_batch)
        for m in range(n_micro):
            sl = slice(m * args.micro_batch, (m + 1) * args.micro_batch)
            ids_m = input_ids[sl]
            attn_m = attn[sl]
            mask_m = label_mask[sl]
            adv_m = torch.tensor(advantages[sl.start:sl.stop], device=device, dtype=torch.float32)

            with torch.no_grad(), policy.disable_adapter():
                policy.config.use_cache = False
                ref_logp, _ = completion_logprobs(policy, ids_m, attn_m, mask_m)
            logp, mask = completion_logprobs(policy, ids_m, attn_m, mask_m)
            logp = logp.float()
            ref_logp = ref_logp.float()
            old_logp = logp.detach()
            ratio = torch.exp(logp - old_logp)
            adv = adv_m.unsqueeze(1).expand_as(logp)
            unclipped = ratio * adv
            clipped = torch.clamp(ratio, 1 - args.clip_eps, 1 + args.clip_eps) * adv
            per_token = -torch.min(unclipped, clipped)
            diff = ref_logp - logp
            kl = torch.exp(diff) - diff - 1.0
            per_token = per_token + args.kl_beta * kl
            denom = mask.float().sum().clamp(min=1.0)
            loss = (per_token * mask.float()).sum() / denom / n_micro
            loss.backward()
            loss_sum += float(loss.item())
            kl_sum += float(((kl * mask.float()).sum() / denom).item())
            total_tokens += int(mask.sum().item())

        torch.nn.utils.clip_grad_norm_(trainable, 1.0)
        optimizer.step()
        scheduler.step()

        mean_r = sum(rewards) / len(rewards)
        exact_rate = sum(1 for o in outcomes if o == "exact") / len(outcomes)
        nocall_idx = [k for k, (row_idx, _prompt) in enumerate(expanded) if batch_rows[row_idx].get("target") == "nocall"]
        nocall_ok = (sum(1 for k in nocall_idx if outcomes[k] == "correct_nocall") / len(nocall_idx)) if nocall_idx else None
        entry = {
            "step": step + 1,
            "reward_mean": round(mean_r, 4),
            "reward_max": round(max(rewards), 3),
            "reward_min": round(min(rewards), 3),
            "exact_rate": round(exact_rate, 4),
            "nocall_acc": round(nocall_ok, 4) if nocall_ok is not None else None,
            "kl": round(kl_sum / n_micro, 5),
            "loss": round(loss_sum, 5),
            "tokens": total_tokens,
            "lr": round(float(scheduler.get_last_lr()[0]), 8),
            "elapsed_s": round(time.time() - started, 1),
            "step_s": round(time.time() - t0, 1),
        }
        history.append(entry)
        if (step + 1) % args.log_every == 0 or step == 0 or step == total_steps - 1:
            print(json.dumps(entry), flush=True)

    policy.save_pretrained(out_dir)
    meta = {
        "task": "toolcall_grpo",
        "generated_at": dt.datetime.now(dt.UTC).isoformat(),
        "base_model": Path(args.model_path).name,
        "sft_adapter": Path(args.sft_adapter).name if args.sft_adapter else None,
        "adapter_dir": str(out_dir),
        "args": vars(args),
        "trainable_params": sum(p.numel() for p in trainable),
        "elapsed_s": round(time.time() - started, 1),
        "history": history,
    }
    (out_dir / "grpo_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"saved": str(out_dir), "steps": total_steps, "elapsed_s": meta["elapsed_s"]}), flush=True)


if __name__ == "__main__":
    main()
