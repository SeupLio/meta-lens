"""Build function-calling training data from public datasets with BFCL decontamination.

Sources (downloaded from hf-mirror into data/external/toolcall/):
- Team-ACE/ToolACE (Apache-2.0): ``toolace_data.json`` -> call examples
- nvidia/When2Call (CC-BY-4.0): ``when2call_train_sft.jsonl`` -> no-call examples

Outputs (data/toolcall/):
- sft_train.jsonl      : {"messages": [...user], "tools": [...], "target": "call"|"nocall", "gold_calls": [...], "source": ...}
- grpo_prompts.jsonl   : held-out prompts with gold_calls (disjoint from SFT)
- decontamination.json : 8-gram overlap statistics against BFCL v4 questions
"""
from __future__ import annotations

import argparse
import ast
import json
import random
import re
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SRC = ROOT / "data" / "external" / "toolcall"
DEFAULT_OUT = ROOT / "data" / "toolcall"
BFCL_DIR = ROOT / "bench" / "data" / "bfcl"
TOOLACE_MARKER = "Here is a list of functions in JSON format that you can invoke:"
NAME_RE = re.compile(r"[^A-Za-z0-9_-]+")
CLARIFY_RE = re.compile(r"could you|please (specify|provide|clarify)|need (more|additional) (information|details)|let me know|clarify", re.I)
WORD_RE = re.compile(r"[a-z0-9_]+")

_TYPE_MAP = {
    "dict": "object", "dictionary": "object", "object": "object",
    "list": "array", "array": "array", "tuple": "array",
    "str": "string", "string": "string", "text": "string",
    "int": "integer", "integer": "integer",
    "float": "number", "number": "number", "double": "number",
    "bool": "boolean", "boolean": "boolean",
}


def sanitize_name(name: str) -> str:
    cleaned = NAME_RE.sub("_", str(name).strip()).strip("_")
    return cleaned or "func"


def normalize_schema(node: Any) -> Any:
    if not isinstance(node, dict):
        return node
    out: dict[str, Any] = {}
    for key, value in node.items():
        if key in ("optional", "default", "required") and not isinstance(value, (list, bool)):
            continue
        if key == "type" and isinstance(value, str):
            out[key] = _TYPE_MAP.get(value.lower(), value)
        elif key == "properties" and isinstance(value, dict):
            out[key] = {k: normalize_schema(v) for k, v in value.items()}
        elif key == "items":
            out[key] = normalize_schema(value)
        elif key == "required" and isinstance(value, list):
            out[key] = [str(x) for x in value]
        else:
            out[key] = value
    if out.get("type") == "object" and "properties" not in out:
        out["properties"] = {}
    return out


def normalize_tools(raw_tools: list[Any]) -> list[dict[str, Any]]:
    tools = []
    for item in raw_tools:
        if isinstance(item, str):
            try:
                item = json.loads(item)
            except Exception:  # noqa: BLE001
                continue
        if not isinstance(item, dict):
            continue
        fn = item.get("function") if isinstance(item.get("function"), dict) else item
        name = fn.get("name") or item.get("name")
        if not name:
            continue
        params = fn.get("parameters") or {"type": "object", "properties": {}}
        params = normalize_schema(params)
        if not isinstance(params, dict) or params.get("type") != "object":
            params = {"type": "object", "properties": {}}
        tools.append({
            "type": "function",
            "function": {
                "name": sanitize_name(name),
                "description": str(fn.get("description") or ""),
                "parameters": params,
            },
        })
    return tools


def _split_top_level(text: str) -> list[str]:
    parts, depth, quote, buf = [], 0, "", []
    for ch in text:
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = ""
            continue
        if ch in ("'", '"'):
            quote = ch
            buf.append(ch)
        elif ch in "([{":
            depth += 1
            buf.append(ch)
        elif ch in ")]}":
            depth -= 1
            buf.append(ch)
        elif ch == "," and depth == 0:
            parts.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
    if "".join(buf).strip():
        parts.append("".join(buf).strip())
    return [p for p in parts if p]


def parse_call_text(text: str, valid_names: set[str]) -> list[dict[str, Any]] | None:
    """Parse ToolACE ``[Func(a=1, b="x"), Func2()]`` into structured calls."""
    stripped = (text or "").strip()
    if not (stripped.startswith("[") and stripped.endswith("]")):
        return None
    inner = stripped[1:-1].strip()
    if not inner:
        return None
    calls: list[dict[str, Any]] = []
    for part in _split_top_level(inner):
        if not part.endswith(")") or "(" not in part:
            return None
        name, _, args_text = part.partition("(")
        name = sanitize_name(name)
        args_text = args_text[:-1].strip()
        if valid_names and name not in valid_names:
            return None
        try:
            call = ast.parse(f"_({args_text})", mode="eval").body
            if not isinstance(call, ast.Call) or call.args:
                return None
            args = {kw.arg: ast.literal_eval(kw.value) for kw in call.keywords if kw.arg}
        except Exception:  # noqa: BLE001
            return None
        calls.append({"name": name, "arguments": args})
    return calls or None


def parse_toolace_tools(system_text: str) -> list[dict[str, Any]]:
    idx = system_text.find(TOOLACE_MARKER)
    if idx < 0:
        return []
    start = system_text.find("[", idx)
    if start < 0:
        return []
    try:
        raw, _ = json.JSONDecoder().raw_decode(system_text[start:])
    except Exception:  # noqa: BLE001
        return []
    return normalize_tools(raw if isinstance(raw, list) else [])


def load_toolace(path: Path) -> list[dict[str, Any]]:
    rows = json.loads(path.read_text(encoding="utf-8"))
    examples: list[dict[str, Any]] = []
    for row in rows:
        tools = parse_toolace_tools(row.get("system", ""))
        if not tools or len(tools) > 20:
            continue
        names = {t["function"]["name"] for t in tools}
        conv = row.get("conversations") or []
        # 只取“首轮 user -> assistant 调用”的样例，与 BFCL 单轮工具定义格式对齐
        if len(conv) < 2 or conv[0].get("from") != "user" or conv[1].get("from") != "assistant":
            continue
        calls = parse_call_text(conv[1].get("value", ""), names)
        if not calls:
            continue
        examples.append({
            "messages": [{"role": "user", "content": str(conv[0].get("value", "")).strip()}],
            "tools": tools,
            "target": "call",
            "gold_calls": calls,
            "source": "toolace",
        })
    return examples


def load_when2call(path: Path, limit: int) -> list[dict[str, Any]]:
    examples: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            tools = normalize_tools(row.get("tools") or [])
            if not tools or len(tools) > 12:
                continue
            msgs = row.get("messages") or []
            user = next((m.get("content") for m in msgs if m.get("role") == "user"), None)
            assistant = next((m.get("content") for m in msgs if m.get("role") == "assistant"), None)
            if not user or not assistant or "<tool_call>" in str(assistant) or "[" in str(assistant)[:1]:
                continue
            if len(str(assistant)) > 400:
                continue
            # 过滤“请补充参数/请问您指的是…”的澄清式回答：这类样本会让模型在参数不全时反问而不是调用工具
            if "?" in str(assistant) or CLARIFY_RE.search(str(assistant)):
                continue
            examples.append({
                "messages": [{"role": "user", "content": str(user).strip()}],
                "tools": tools,
                "target": "nocall",
                "gold_calls": [],
                "gold_text": str(assistant).strip(),
                "source": "when2call",
            })
            if len(examples) >= limit * 3:
                break
    return examples


def _ngrams(text: str, n: int = 8) -> set[tuple[str, ...]]:
    words = WORD_RE.findall(text.lower())
    if len(words) < n:
        return {tuple(words)} if words else set()
    return {tuple(words[i:i + n]) for i in range(len(words) - n + 1)}


def load_bfcl_queries() -> list[str]:
    queries: list[str] = []
    if not BFCL_DIR.exists():
        return queries
    for path in sorted(BFCL_DIR.glob("BFCL_v4_*.json")):
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            turns = (obj.get("question") or [[]])[0]
            users = [t.get("content", "") for t in turns if t.get("role") == "user"]
            if users:
                queries.append(str(users[-1]))
    return queries


def decontaminate(examples: list[dict[str, Any]], bfcl_ngrams: set[tuple[str, ...]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    kept, dropped = [], []
    for ex in examples:
        grams = _ngrams(ex["messages"][0]["content"])
        if grams & bfcl_ngrams:
            dropped.append(ex)
        else:
            kept.append(ex)
    stats = {
        "checked": len(examples),
        "dropped_overlap": len(dropped),
        "kept": len(kept),
        "bfcl_queries": len(bfcl_ngrams),
        "ngram": 8,
    }
    return kept, stats


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--source-dir", default=str(DEFAULT_SRC))
    ap.add_argument("--out-dir", default=str(DEFAULT_OUT))
    ap.add_argument("--sft-calls", type=int, default=5000)
    ap.add_argument("--sft-nocall", type=int, default=400)
    ap.add_argument("--grpo-calls", type=int, default=400)
    ap.add_argument("--grpo-nocall", type=int, default=100)
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()

    src = Path(args.source_dir)
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    rng = random.Random(args.seed)

    calls = load_toolace(src / "toolace_data.json")
    nocalls = load_when2call(src / "when2call_train_sft.jsonl", limit=max(args.sft_nocall, args.grpo_nocall))
    bfcl_ngrams: set[tuple[str, ...]] = set()
    for q in load_bfcl_queries():
        bfcl_ngrams |= _ngrams(q)
    calls, call_stats = decontaminate(calls, bfcl_ngrams)
    nocalls, nocall_stats = decontaminate(nocalls, bfcl_ngrams)
    rng.shuffle(calls)
    rng.shuffle(nocalls)

    need_calls = args.sft_calls + args.grpo_calls
    need_nocalls = args.sft_nocall + args.grpo_nocall
    if len(calls) < need_calls or len(nocalls) < need_nocalls:
        raise SystemExit(f"数据不足: calls={len(calls)} need={need_calls}, nocalls={len(nocalls)} need={need_nocalls}")

    sft = calls[:args.sft_calls] + nocalls[:args.sft_nocall]
    grpo = calls[args.sft_calls:need_calls] + nocalls[args.sft_nocall:need_nocalls]
    rng.shuffle(sft)
    rng.shuffle(grpo)

    for name, rows in (("sft_train.jsonl", sft), ("grpo_prompts.jsonl", grpo)):
        with (out / name).open("w", encoding="utf-8") as fh:
            for row in rows:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    stats = {
        "source_dir": str(src),
        "seed": args.seed,
        "toolace_raw_parsed": call_stats["checked"] + call_stats["dropped_overlap"],
        "when2call_parsed": nocall_stats["checked"] + nocall_stats["dropped_overlap"],
        "decontamination_calls": call_stats,
        "decontamination_nocalls": nocall_stats,
        "sft_train": {"total": len(sft), "call": args.sft_calls, "nocall": args.sft_nocall},
        "grpo_prompts": {"total": len(grpo), "call": args.grpo_calls, "nocall": args.grpo_nocall},
    }
    (out / "decontamination.json").write_text(json.dumps(stats, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(stats, ensure_ascii=False))


if __name__ == "__main__":
    main()
