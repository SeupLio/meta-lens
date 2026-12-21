"""Verifiable reward for tool-calling GRPO (no LLM judge).

Parses model output with the same adapter used at BFCL eval time
(``agent.local_model.parse_tool_calls``) and compares structured calls with the
gold calls from public training data (ToolACE / When2Call).
"""
from __future__ import annotations

import json
import re
from typing import Any

TAG_RE = re.compile(r"<tool_call>\s*(.*?)\s*</tool_call>", re.S)


def _norm_value(value: Any) -> Any:
    if isinstance(value, bool):
        return ("bool", value)
    if isinstance(value, (int, float)):
        return ("num", round(float(value), 6))
    if isinstance(value, str):
        text = value.strip()
        try:
            return ("num", round(float(text), 6))
        except ValueError:
            lowered = text.lower()
            if lowered in ("true", "false"):
                return ("bool", lowered == "true")
            return ("str", text)
    if isinstance(value, list):
        return ("list", tuple(_norm_value(v) for v in value))
    if isinstance(value, dict):
        return ("dict", tuple(sorted((str(k), _norm_value(v)) for k, v in value.items())))
    return ("other", value)


def _args_match(pred: dict[str, Any], gold: dict[str, Any]) -> tuple[bool, float]:
    """Exact match or partial key ratio for one call's arguments."""
    if _norm_value(pred) == _norm_value(gold):
        return True, 1.0
    keys = set(gold)
    if not keys:
        return False, 0.0
    hit = sum(1 for k in keys if k in pred and _norm_value(pred[k]) == _norm_value(gold[k]))
    return False, hit / len(keys)


def score_calls(pred_calls: list[dict[str, Any]], gold_calls: list[dict[str, Any]]) -> dict[str, Any]:
    """Order-insensitive multiset matching of predicted vs gold calls."""
    if not gold_calls:
        return {"exact": not pred_calls, "name_match": not pred_calls, "arg_partial": 0.0, "matched": 0}
    remaining = list(range(len(gold_calls)))
    exact_hits = 0
    name_hits = 0
    arg_scores: list[float] = []
    for pred in pred_calls:
        best_idx, best_exact, best_partial = None, False, -1.0
        for idx in remaining:
            gold = gold_calls[idx]
            if pred.get("name") != gold.get("name"):
                continue
            exact, partial = _args_match(pred.get("args") or {}, gold.get("arguments") or {})
            if exact:
                best_idx, best_exact, best_partial = idx, True, 1.0
                break
            if partial > best_partial:
                best_idx, best_exact, best_partial = idx, False, partial
        if best_idx is not None:
            remaining.remove(best_idx)
            name_hits += 1
            arg_scores.append(best_partial)
            if best_exact:
                exact_hits += 1
    exact = exact_hits == len(gold_calls) and len(pred_calls) == len(gold_calls)
    return {
        "exact": exact,
        "name_match": name_hits == len(gold_calls) and len(pred_calls) == len(gold_calls),
        "arg_partial": sum(arg_scores) / max(1, len(gold_calls)),
        "matched": exact_hits,
    }


def toolcall_reward(text: str, gold_calls: list[dict[str, Any]], target: str) -> tuple[float, dict[str, Any]]:
    """Scalar reward in roughly [-0.6, 1.2] plus diagnostics."""
    from agent.local_model import parse_tool_calls

    has_tag = bool(TAG_RE.search(text or ""))
    calls = parse_tool_calls(text or "")
    detail: dict[str, Any] = {"has_tag": has_tag, "n_calls": len(calls), "target": target}
    if target == "nocall":
        if not calls:
            reward = 1.0 if (text or "").strip() else 0.3
            detail["outcome"] = "correct_nocall"
        else:
            reward = -0.5
            detail["outcome"] = "wrong_call_on_nocall"
        return reward, detail
    # target == "call"
    if not calls:
        detail["outcome"] = "no_call"
        return 0.0, detail
    score = score_calls(calls, gold_calls)
    detail.update(score)
    reward = 0.0
    reward += 0.1 if has_tag else 0.05
    if score["exact"]:
        reward += 1.0
        detail["outcome"] = "exact"
    elif score["name_match"]:
        reward += 0.3 + 0.4 * score["arg_partial"]
        detail["outcome"] = "name_only"
    else:
        reward += 0.2 * score["arg_partial"]
        detail["outcome"] = "partial"
    return reward, detail


def reward_summary(rewards: list[float]) -> str:
    return json.dumps({"n": len(rewards), "mean": round(sum(rewards) / max(1, len(rewards)), 4)})
