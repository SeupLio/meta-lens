"""BFCL v4 function-calling benchmark runner using an OpenAI-compatible model.

The questions and possible answers are the official Berkeley Function Calling
Leaderboard v4 files (see bench/data/bfcl). Grading uses the official
``bfcl_eval`` AST checker (``bfcl_eval.eval_checker.ast_eval.ast_checker``) plus
the official irrelevance rule (no tool call expected).

Usage:
    export ML_LLM_BASE_URL=... ML_LLM_API_KEY=... ML_LLM_MODEL=step-5
    export BFCL_EVAL_PATH=/path/to/extracted/bfcl_eval   # optional if pip installed
    python -m bench.bfcl_eval --categories simple_javascript,multiple,parallel,irrelevance \
        --limit 50 --workers 4 --out runs/bfcl_eval.json
"""
from __future__ import annotations

import argparse
import concurrent.futures
import copy
import datetime as dt
import json
import os
import sys
import time
import types
from pathlib import Path
from typing import Any

from agent.llm_client import LLMClient, LLMConfig, LLMError

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATA = ROOT / "bench" / "data" / "bfcl"
DEFAULT_CATEGORIES = ["simple_javascript", "multiple", "parallel", "irrelevance"]
GRADER_VERSION = "bfcl-eval 2026.3.23 (official ast_checker)"


def parse_jsonl(path: Path) -> list[dict[str, Any]]:
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        rows.append(json.loads(line))
    return rows


def load_cases(data_dir: Path, category: str, limit: int | None, offset: int = 0) -> list[dict[str, Any]]:
    questions = parse_jsonl(data_dir / f"BFCL_v4_{category}.json")
    answers: dict[str, Any] = {}
    answer_file = data_dir / "possible_answer" / f"BFCL_v4_{category}.json"
    if answer_file.exists():
        for row in parse_jsonl(answer_file):
            if "ground_truth" in row:
                answers[str(row["id"])] = row["ground_truth"]
    selected = questions[offset:] if offset else questions
    if limit is not None:
        selected = selected[:limit]
    cases = []
    for q in selected:
        qid = str(q["id"])
        if "irrelevance" in category:
            ground_truth = None  # official rule: no call expected
        else:
            ground_truth = answers.get(qid)
        cases.append({"id": qid, "category": category, "question": q, "ground_truth": ground_truth})
    return cases


def extract_query(question: dict[str, Any]) -> str:
    turns = (question.get("question") or [[]])[0]
    users = [t for t in turns if t.get("role") == "user"]
    return str(users[-1].get("content", "")) if users else ""


def normalize_type(value: Any) -> str:
    text = str(value or "").lower()
    if text in ("dict", "dictionary", "object"):
        return "object"
    if text in ("array", "list", "tuple"):
        return "array"
    if text in ("string", "str"):
        return "string"
    if text in ("integer", "int"):
        return "integer"
    if text in ("float", "number", "double"):
        return "number"
    if text in ("boolean", "bool"):
        return "boolean"
    if text == "any":
        return "string"
    return text or "string"


def normalize_schema(node: Any) -> dict[str, Any]:
    if not isinstance(node, dict):
        return {"type": "string"}
    out = {k: copy.deepcopy(v) for k, v in node.items() if k not in ("optional", "default")}
    if "type" in out:
        out["type"] = normalize_type(out["type"])
    if isinstance(out.get("properties"), dict):
        out["properties"] = {k: normalize_schema(v) for k, v in out["properties"].items()}
    if "items" in out:
        out["items"] = normalize_schema(out["items"])
    if out.get("type") == "object" and "properties" not in out:
        out["properties"] = {}
    return out


def sanitize_name(name: str) -> str:
    # OpenAI tool names allow [A-Za-z0-9_-]; BFCL uses dots (e.g. spotify.play).
    # The official checker maps dots to underscores when underscore_to_dot=True.
    return name.replace(".", "_")


def to_openai_tools(functions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    tools = []
    for fn in functions or []:
        params = normalize_schema(fn.get("parameters") or {"type": "object", "properties": {}})
        if params.get("type") != "object":
            params = {"type": "object", "properties": {}}
        tools.append({
            "type": "function",
            "function": {
                "name": sanitize_name(str(fn.get("name", ""))),
                "description": str(fn.get("description", "")),
                "parameters": params,
            },
        })
    return tools


_OFFICIAL: dict[str, Any] = {}


def load_official_checker(model_name: str, bfcl_eval_path: str | None = None):
    """Import the official bfcl_eval AST checker without its heavy optional deps."""
    if _OFFICIAL.get("model_name") == model_name:
        return _OFFICIAL["ast_checker"], _OFFICIAL["Language"]
    path = bfcl_eval_path or os.environ.get("BFCL_EVAL_PATH", "")
    if path:
        sys.path.insert(0, str(Path(path)))
    # ast_checker imports model_config -> all provider handlers (anthropic, cohere...).
    # We only need the AST checker; provide the tiny config object it reads.
    stub = types.ModuleType("bfcl_eval.constants.model_config")

    class _Cfg:
        underscore_to_dot = True

    stub.MODEL_CONFIG_MAPPING = {model_name: _Cfg(), model_name.replace("_", "/"): _Cfg()}
    sys.modules["bfcl_eval.constants.model_config"] = stub
    try:
        from bfcl_eval.constants.enums import Language
        from bfcl_eval.eval_checker.ast_eval.ast_checker import ast_checker
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(
            "无法导入官方 bfcl_eval 检查器。请执行 `pip install --no-deps bfcl-eval` "
            "或设置 BFCL_EVAL_PATH 指向解压后的 bfcl_eval 包目录。原始错误: " + str(exc)
        ) from exc
    _OFFICIAL.update({"model_name": model_name, "ast_checker": ast_checker, "Language": Language})
    return ast_checker, Language


def to_js_literal(value: Any) -> str:
    """OpenAI tool calls return JSON values; BFCL's JavaScript checker expects JS literals as strings."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False)


def grade_case(case: dict[str, Any], produced: list[dict[str, Any]], model_name: str,
               ast_checker, Language) -> dict[str, Any]:
    category = case["category"]
    if "irrelevance" in category:
        if not produced:
            return {"valid": True, "error": [], "error_type": ""}
        return {
            "valid": False,
            "error": ["Valid syntax. Successfully decode AST when it should not."],
            "error_type": "irrelevance_error:decoder_success",
        }
    if case["ground_truth"] is None:
        return {"valid": False, "error": ["missing possible_answer for this id"], "error_type": "missing_answer"}
    is_js = "javascript" in category
    model_output = []
    for p in produced:
        args = p["args"]
        if is_js and isinstance(args, dict):
            args = {k: to_js_literal(v) for k, v in args.items()}
        model_output.append({p["name"]: args})
    language = Language.JAVASCRIPT if is_js else Language.PYTHON
    return ast_checker(
        case["question"].get("function", []),
        model_output,
        case["ground_truth"],
        language,
        category,
        model_name,
    )


def run_case(client: LLMClient, case: dict[str, Any], model_name: str, ast_checker, Language,
             max_tokens: int = 512) -> dict[str, Any]:
    question = case["question"]
    query = extract_query(question)
    tools = to_openai_tools(question.get("function") or [])
    started = time.perf_counter()
    error = None
    produced: list[dict[str, Any]] = []
    usage: dict[str, Any] = {}
    try:
        response = client.chat(
            [{"role": "user", "content": query}],
            tools=tools or None,
            tool_choice="auto" if tools else None,
            temperature=0.0,
            max_tokens=max_tokens,
        )
        usage = response.get("usage") or {}
        for tc in response["tool_calls"]:
            raw = tc.get("arguments") or "{}"
            try:
                args = json.loads(raw)
                if not isinstance(args, dict):
                    raise ValueError("arguments is not a JSON object")
            except Exception as exc:  # noqa: BLE001
                args = {"__invalid_json__": raw}
                error = f"invalid arguments JSON: {exc}"
            produced.append({"name": tc["name"], "args": args})
    except LLMError as exc:
        error = str(exc)
    elapsed_ms = (time.perf_counter() - started) * 1000
    if error and not produced:
        verdict = {"valid": False, "error": [error], "error_type": "llm_error"}
    else:
        verdict = grade_case(case, produced, model_name, ast_checker, Language)
    return {
        "id": case["id"],
        "category": case["category"],
        "query": query,
        "produced": produced,
        "valid": bool(verdict.get("valid")),
        "error": verdict.get("error") or ([error] if error else []),
        "error_type": verdict.get("error_type") or ("llm_error" if error else ""),
        "latency_ms": round(elapsed_ms, 1),
        "usage": usage,
        "tool_calls": len(produced),
    }


def run_cases_local(model, cases: list[dict[str, Any]], model_name: str, ast_checker, Language,
                    max_tokens: int = 256, batch_size: int = 8) -> list[dict[str, Any]]:
    """Batched local-model evaluation: same prompts/tools and official grader as the API path."""
    from agent.local_model import parse_tool_calls, render_prompt

    results: list[dict[str, Any]] = []
    for start in range(0, len(cases), batch_size):
        chunk = cases[start:start + batch_size]
        prompts = []
        for case in chunk:
            tools = to_openai_tools(case["question"].get("function") or [])
            prompts.append(render_prompt(
                model.tokenizer,
                [{"role": "user", "content": extract_query(case["question"])}],
                tools or None,
            ))
        out = model.generate_batch(prompts, max_new_tokens=max_tokens)
        per_ms = out["elapsed_ms"] / max(1, len(chunk))
        for i, case in enumerate(chunk):
            calls = parse_tool_calls(out["texts"][i])
            produced = [{"name": c["name"], "args": c["args"]} for c in calls]
            verdict = grade_case(case, produced, model_name, ast_checker, Language)
            pt, ct = out["prompt_tokens"][i], out["completion_tokens"][i]
            results.append({
                "id": case["id"],
                "category": case["category"],
                "query": extract_query(case["question"]),
                "produced": produced,
                "valid": bool(verdict.get("valid")),
                "error": verdict.get("error") or [],
                "error_type": verdict.get("error_type") or "",
                "latency_ms": round(per_ms, 1),
                "usage": {"prompt_tokens": pt, "completion_tokens": ct, "total_tokens": pt + ct},
                "tool_calls": len(produced),
            })
    return results


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=str(DEFAULT_DATA))
    ap.add_argument("--categories", default=",".join(DEFAULT_CATEGORIES))
    ap.add_argument("--limit", type=int, default=50, help="每题类取前 N 题；<=0 表示全部")
    ap.add_argument("--offset", type=int, default=0)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--max-tokens", type=int, default=512)
    ap.add_argument("--model", default=None)
    ap.add_argument("--bfcl-eval-path", default=None)
    ap.add_argument("--backend", choices=["api", "local"], default="api")
    ap.add_argument("--model-path", default=None, help="本地模型目录（backend=local）")
    ap.add_argument("--adapter-path", default=None, help="可选 PEFT LoRA 适配器目录（backend=local）")
    ap.add_argument("--batch-size", type=int, default=8, help="本地模型批量生成大小")
    ap.add_argument("--out", default="runs/bfcl_eval.json")
    args = ap.parse_args()

    data_dir = Path(args.data)
    categories = [c.strip() for c in args.categories.split(",") if c.strip()]
    limit = args.limit if args.limit and args.limit > 0 else None

    local_model = None
    if args.backend == "local":
        if not args.model_path:
            raise SystemExit("--backend local 需要 --model-path")
        from agent.local_model import LocalModel

        local_model = LocalModel(
            args.model_path, adapter_path=args.adapter_path,
            max_new_tokens=args.max_tokens, batch_size=args.batch_size,
        )
        model_label = args.model or local_model.model_name
        ast_checker, Language = load_official_checker(model_label, args.bfcl_eval_path)
    else:
        config = LLMConfig.from_env(model=args.model)
        client = LLMClient(config)
        model_label = config.model
        ast_checker, Language = load_official_checker(model_label, args.bfcl_eval_path)

    all_results: list[dict[str, Any]] = []
    started_at = dt.datetime.now(dt.UTC).isoformat()
    for category in categories:
        cases = load_cases(data_dir, category, limit, args.offset)
        print(f"[bfcl] {category}: {len(cases)} cases", flush=True)
        category_results: list[dict[str, Any]] = []
        if local_model is not None:
            for start in range(0, len(cases), args.batch_size):
                chunk = cases[start:start + args.batch_size]
                category_results.extend(run_cases_local(
                    local_model, chunk, model_label, ast_checker, Language,
                    args.max_tokens, args.batch_size,
                ))
                done = len(category_results)
                if done % 16 < args.batch_size or done == len(cases):
                    print(f"  {category}: {done}/{len(cases)}", flush=True)
        elif args.workers <= 1:
            for case in cases:
                res = run_case(client, case, model_label, ast_checker, Language, args.max_tokens)
                category_results.append(res)
                if len(category_results) % 10 == 0:
                    print(f"  {category}: {len(category_results)}/{len(cases)}", flush=True)
        else:
            with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
                futures = [pool.submit(run_case, client, case, model_label, ast_checker, Language, args.max_tokens)
                           for case in cases]
                for idx, fut in enumerate(concurrent.futures.as_completed(futures), 1):
                    category_results.append(fut.result())
                    if idx % 10 == 0 or idx == len(cases):
                        print(f"  {category}: {idx}/{len(cases)}", flush=True)
        order = {c["id"]: i for i, c in enumerate(cases)}
        category_results.sort(key=lambda r: order.get(r["id"], 0))
        all_results.extend(category_results)

    summary_by_category = []
    for category in categories:
        rows = [r for r in all_results if r["category"] == category]
        passed = sum(1 for r in rows if r["valid"])
        usage_totals = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        for r in rows:
            for k in usage_totals:
                usage_totals[k] += int((r.get("usage") or {}).get(k) or 0)
        summary_by_category.append({
            "category": category,
            "total": len(rows),
            "passed": passed,
            "accuracy": round(passed / len(rows), 4) if rows else None,
            "avg_tool_calls": round(sum(r["tool_calls"] for r in rows) / len(rows), 3) if rows else None,
            "avg_latency_ms": round(sum(r["latency_ms"] for r in rows) / len(rows), 1) if rows else None,
            "usage": usage_totals,
            "failures": [r for r in rows if not r["valid"]][:10],
        })
    total = len(all_results)
    passed = sum(1 for r in all_results if r["valid"])
    result = {
        "generated_at": started_at,
        "finished_at": dt.datetime.now(dt.UTC).isoformat(),
        "benchmark": "Berkeley Function Calling Leaderboard (BFCL) v4",
        "source": "https://github.com/ShishirPatil/gorilla (berkeley-function-call-leaderboard)",
        "grader": GRADER_VERSION,
        "model": model_label,
        "backend": args.backend,
        "adapter": (args.adapter_path.rstrip("/\\").split("/")[-1].split("\\")[-1] if args.adapter_path else None),
        "model_path": (args.model_path.rstrip("/\\").split("/")[-1].split("\\")[-1] if args.model_path else None),
        "max_tokens": args.max_tokens,
        "categories": categories,
        "limit_per_category": limit,
        "offset": args.offset,
        "total": total,
        "passed": passed,
        "accuracy": round(passed / total, 4) if total else None,
        "by_category": summary_by_category,
        "details": all_results,
    }
    out_path = Path(args.out)
    if not out_path.is_absolute():
        out_path = ROOT / out_path
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({
        "out": str(out_path),
        "model": model_label,
        "backend": args.backend,
        "total": total,
        "passed": passed,
        "accuracy": result["accuracy"],
        "by_category": {c["category"]: c["accuracy"] for c in summary_by_category},
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
