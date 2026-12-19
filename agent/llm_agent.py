"""Real LLM tool-calling agent over the Meta-Lens semantic layer.

Unlike the deterministic governed workflow in ``agent/workflow.py``, this agent
lets an OpenAI-compatible model plan tool calls, inspect errors and retry, and
finally produce a cited answer. Every numeric claim is verified against the
query results collected in the same run; failed verification is fed back to the
model for correction (bounded number of steps).
"""
from __future__ import annotations

import argparse
import json
import math
import shutil
import tempfile
from pathlib import Path
from typing import Any

from agent.llm_client import LLMClient, LLMConfig, LLMError
from agent.verifier import verify_report
from common import paths
from semantic.executor import DuckDBExecutor, Ledger, SemanticSession
from semantic.loader import load_domain
from semantic.schema import MetricQuery

DOMAINS = ("game", "video")

TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "list_metrics",
            "description": "列出当前业务域所有可用指标（名称、类型、说明）。不确定指标名时先调用它。",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "describe_metric",
            "description": "查看某个指标的定义（分子/分母/表达式）以及当前域可用维度。",
            "parameters": {
                "type": "object",
                "properties": {"metric": {"type": "string", "description": "指标名，如 ctr、impressions"}},
                "required": ["metric"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "query_metrics",
            "description": "通过 MetricQL 执行受控查询，返回 query_id、生成的 SQL 与结果行。只能查询语义层允许的指标与维度。",
            "parameters": {
                "type": "object",
                "properties": {
                    "metrics": {"type": "array", "items": {"type": "string"}, "description": "要查询的指标名列表"},
                    "group_by": {"type": "array", "items": {"type": "string"}, "description": "分组维度引用列表，格式 <model>__<dim>，例如 video_impression__tab；先用 describe_metric 查看可用维度引用"},
                    "time": {
                        "type": "object",
                        "description": "时间范围；需要按天等粒度查询时使用",
                        "properties": {
                            "dimension": {"type": "string", "description": "时间维度引用，格式 <model>__<dim>，例如 video_impression__dt"},
                            "grain": {"type": "string", "description": "day/week/month/quarter/year"},
                            "start": {"type": "string", "description": "起始日期 YYYY-MM-DD"},
                            "end": {"type": "string", "description": "结束日期 YYYY-MM-DD，可省略"},
                        },
                        "required": ["dimension", "start"],
                    },
                    "where": {
                        "type": "array",
                        "description": "维度过滤条件列表",
                        "items": {
                            "type": "object",
                            "properties": {
                                "dim": {"type": "string"},
                                "op": {"type": "string"},
                                "value": {},
                            },
                            "required": ["dim", "op"],
                        },
                    },
                    "order_by": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "metric": {"type": "string", "description": "按指标排序时填写指标名"},
                                "dim": {"type": "string", "description": "按维度排序时填写维度引用"},
                                "desc": {"type": "boolean", "description": "是否降序，true 为降序"},
                            },
                        },
                    },
                    "limit": {"type": "integer", "description": "返回行数上限，默认 50"},
                },
                "required": ["metrics"],
            },
        },
    },
]


def _jsonable(value: Any) -> Any:
    if isinstance(value, float):
        return None if math.isnan(value) or math.isinf(value) else value
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if hasattr(value, "item"):
        try:
            return value.item()
        except Exception:  # noqa: BLE001
            pass
    return value


def _compact_rows(rows: list[dict[str, Any]], limit: int = 60) -> list[dict[str, Any]]:
    return [_jsonable(row) for row in rows[:limit]]


class MetaLensAgent:
    def __init__(self, client: LLMClient, domain: str = "video", db_path: Path | None = None,
                 max_steps: int = 8, max_rows: int = 100):
        if domain not in DOMAINS:
            raise ValueError(f"unsupported domain: {domain}")
        self.client = client
        self.domain = domain
        self.max_steps = max_steps
        self.max_rows = max_rows
        self.graph = load_domain(domain)
        self._tmp_dir = tempfile.mkdtemp(prefix="meta_lens_agent_")
        ledger_path = Path(self._tmp_dir) / "ledger.sqlite"
        self.session = SemanticSession(
            self.graph,
            DuckDBExecutor(db_path or (paths.SAMPLE / "lake.duckdb"), read_only=True),
            Ledger(ledger_path),
            "duckdb",
        )
        self.results: dict[str, list[dict[str, Any]]] = {}
        self.usage: dict[str, int] = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        self.trace: list[dict[str, Any]] = []

    def close(self) -> None:
        try:
            self.session.executor.close()
        finally:
            shutil.rmtree(self._tmp_dir, ignore_errors=True)

    def _dimension_refs(self) -> list[dict[str, Any]]:
        dims: dict[str, dict[str, Any]] = {}
        for model in self.graph.models.values():
            for dim in model.dimensions:
                ref = f"{model.name}__{dim.name}"
                dims[ref] = {
                    "ref": ref,
                    "model": model.name,
                    "name": dim.name,
                    "type": dim.type,
                    "description": dim.description,
                    "grains": dim.grains,
                }
        return sorted(dims.values(), key=lambda d: d["ref"])

    def _system_prompt(self) -> str:
        return (
            f"你是 Meta-Lens 的数据分析 Agent，当前业务域是 {self.domain}。\n"
            "规则：\n"
            "1. 必须先调用工具获取数据，禁止凭记忆或心算给出任何数字。\n"
            "2. 不确定指标名或维度时，先调用 list_metrics / describe_metric。"
            "维度引用必须写成 <model>__<dim>（如 video_impression__tab、video_impression__dt），"
            "describe_metric 会返回可用维度引用。order_by 写成 {\"metric\": \"impressions\", \"desc\": true}。\n"
            "3. query_metrics 返回 query_id 和 rows（行号从 0 开始）。最终回答里每个数字都必须紧跟引用，"
            "格式为 [q:<query_id>:<row_index>:<column>]；例如 [q:abc123:0:impressions]。\n"
            "4. 如果数字来自分组维度值（例如维度值本身是数字），也要引用对应维度列。\n"
            "5. 工具返回 error 时，阅读错误信息修正参数后重试，不要放弃。\n"
            "6. 最终回答用中文简洁给出结论，不要输出未在工具结果中出现的数字。\n"
        )

    def _execute_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        try:
            if name == "list_metrics":
                metrics = [
                    {"name": m.name, "type": m.type, "description": m.description}
                    for m in self.graph.metrics.values()
                ]
                return {"domain": self.domain, "count": len(metrics), "metrics": metrics}
            if name == "describe_metric":
                metric_name = str(args.get("metric", ""))
                metric = self.graph.metrics.get(metric_name)
                if metric is None:
                    return {
                        "error": {
                            "type": "UnknownMetric",
                            "message": f"指标 {metric_name!r} 不存在",
                            "available_metrics": sorted(self.graph.metrics.keys()),
                        }
                    }
                dims = self._dimension_refs()
                return {
                    "metric": metric.model_dump(exclude_none=True),
                    "dimensions": dims,
                    "time_dimensions": [d for d in dims if d["type"] == "time"],
                    "dimension_hint": "group_by / time.dimension 必须使用 ref 字段（<model>__<dim>），例如 video_impression__tab。",
                }
            if name == "query_metrics":
                limit = int(args.get("limit") or 50)
                limit = max(1, min(limit, self.max_rows))
                query_payload = {k: v for k, v in args.items() if k in
                                 ("metrics", "group_by", "time", "where", "having", "order_by", "limit")}
                query_payload["limit"] = limit
                query = MetricQuery.model_validate(query_payload)
                result = self.session.query(query, limit=limit)
                rows = _compact_rows(result.rows, self.max_rows)
                self.results[result.query_id] = _jsonable(result.rows)
                return {
                    "query_id": result.query_id,
                    "sql": result.sql,
                    "columns": list(rows[0].keys()) if rows else [],
                    "rows": rows,
                    "row_count": len(result.rows),
                    "truncated": len(result.rows) > len(rows),
                    "elapsed_ms": round(result.elapsed_ms, 2),
                }
            return {"error": {"type": "UnknownTool", "message": f"工具 {name!r} 不在白名单"}}
        except Exception as exc:  # noqa: BLE001
            payload: dict[str, Any] = {"error": {"type": type(exc).__name__, "message": str(exc)[:600]}}
            if name in ("describe_metric", "query_metrics"):
                payload["error"]["available_metrics"] = sorted(self.graph.metrics.keys())
                payload["error"]["available_dimensions"] = [d["ref"] for d in self._dimension_refs()]
                payload["error"]["hint"] = "维度必须使用 <model>__<dim> 引用（如 video_impression__tab），时间维度如 video_impression__dt；可调用 describe_metric 查看。"
            return payload

    def ask(self, question: str) -> dict[str, Any]:
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": self._system_prompt()},
            {"role": "user", "content": question},
        ]
        last_content = ""
        last_verdict = None
        for step in range(1, self.max_steps + 1):
            response = self.client.chat(messages, tools=TOOLS, tool_choice="auto", temperature=0.0, max_tokens=800)
            for key in self.usage:
                self.usage[key] += int((response.get("usage") or {}).get(key) or 0)
            assistant_msg: dict[str, Any] = {"role": "assistant", "content": response["content"] or ""}
            if response["tool_calls"]:
                assistant_msg["tool_calls"] = [
                    {"id": tc["id"], "type": "function",
                     "function": {"name": tc["name"], "arguments": tc["arguments"]}}
                    for tc in response["tool_calls"]
                ]
            messages.append(assistant_msg)

            if response["tool_calls"]:
                for tc in response["tool_calls"]:
                    parse_error = None
                    try:
                        args = json.loads(tc["arguments"] or "{}")
                        if not isinstance(args, dict):
                            raise ValueError("arguments 必须是 JSON 对象")
                    except Exception as exc:  # noqa: BLE001
                        args = {}
                        parse_error = str(exc)
                    if parse_error:
                        tool_result: dict[str, Any] = {"error": {"type": "InvalidArguments", "message": parse_error}}
                    else:
                        tool_result = self._execute_tool(tc["name"], args)
                    summary: dict[str, Any] = {"step": step, "tool": tc["name"], "args": _jsonable(args)}
                    if "error" in tool_result:
                        summary["error"] = tool_result["error"]
                    elif tc["name"] == "query_metrics":
                        summary.update({
                            "query_id": tool_result.get("query_id"),
                            "row_count": tool_result.get("row_count"),
                            "sql": tool_result.get("sql"),
                        })
                    else:
                        summary["result_keys"] = list(tool_result.keys())
                    self.trace.append(summary)
                    messages.append({
                        "role": "tool",
                        "tool_call_id": tc["id"],
                        "name": tc["name"],
                        "content": json.dumps(tool_result, ensure_ascii=False, default=str)[:12000],
                    })
                continue

            last_content = response["content"] or ""
            verdict = verify_report(last_content, self.results)
            last_verdict = verdict
            self.trace.append({
                "step": step,
                "final_answer": last_content,
                "verified": verdict.ok,
                "issues": [issue.__dict__ for issue in verdict.issues],
            })
            if verdict.ok and last_content.strip():
                return self._result(True, last_content, verdict, steps=step)
            messages.append({
                "role": "user",
                "content": (
                    "上一版回答未通过数字引用校验，问题：" +
                    "; ".join(f"{i.kind}:{i.text}" for i in verdict.issues[:5]) +
                    "。请只引用 query_metrics 返回的 rows 中的单元格，格式为 [q:<query_id>:<row_index>:<column>]；"
                    "如果缺少数据，请重新调用工具后再回答。"
                ),
            })
        return self._result(False, last_content, last_verdict, steps=self.max_steps)

    def _result(self, verified: bool, answer: str, verdict, steps: int) -> dict[str, Any]:
        return {
            "mode": "llm_tool_agent",
            "uses_llm": True,
            "model": self.client.config.model,
            "domain": self.domain,
            "verified": verified,
            "answer": answer,
            "issues": [issue.__dict__ for issue in (verdict.issues if verdict else [])],
            "steps": steps,
            "trace": self.trace,
            "query_count": len(self.results),
            "usage": dict(self.usage),
        }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--domain", default="video", choices=DOMAINS)
    ap.add_argument("--question", required=True)
    ap.add_argument("--out", default="runs/llm_agent_demo.json")
    ap.add_argument("--model", default=None)
    ap.add_argument("--max-steps", type=int, default=8)
    args = ap.parse_args()
    try:
        config = LLMConfig.from_env(model=args.model)
        client = LLMClient(config)
    except LLMError as exc:
        raise SystemExit(str(exc)) from exc
    agent = MetaLensAgent(client, domain=args.domain, max_steps=args.max_steps)
    try:
        result = agent.ask(args.question)
    finally:
        agent.close()
    result["question"] = args.question
    out_path = Path(args.out)
    if not out_path.is_absolute():
        out_path = paths.ROOT / out_path
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
    print(json.dumps({
        "out": str(out_path),
        "verified": result["verified"],
        "steps": result["steps"],
        "answer": result["answer"][:500],
        "usage": result["usage"],
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
