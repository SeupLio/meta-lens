"""Offline tests for the real LLM tool-calling agent and BFCL harness helpers."""
from __future__ import annotations

import json
from types import SimpleNamespace

from agent.llm_agent import MetaLensAgent
from bench import bfcl_eval


class FakeClient:
    """Scripted chat client; optionally builds the final answer from the last tool result."""

    def __init__(self, script):
        self.config = SimpleNamespace(model="fake-model")
        self.script = list(script)
        self.calls = 0

    def chat(self, messages, tools=None, tool_choice=None, temperature=0.0, max_tokens=None):
        self.calls += 1
        step = self.script.pop(0)
        if callable(step):
            return step(messages)
        return step


def _tool_call(name, args, call_id="call_1"):
    return {
        "content": "",
        "tool_calls": [{"id": call_id, "name": name, "arguments": json.dumps(args, ensure_ascii=False)}],
        "finish_reason": "tool_calls",
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
    }


def _final(content):
    return {"content": content, "tool_calls": [], "finish_reason": "stop",
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}}


def _last_tool_payload(messages):
    for msg in reversed(messages):
        if msg.get("role") == "tool":
            return json.loads(msg["content"])
    raise AssertionError("no tool message found")


def test_llm_agent_calls_tools_and_verifies_citations():
    def final_from_tool(messages):
        payload = _last_tool_payload(messages)
        qid = payload["query_id"]
        row = payload["rows"][0]
        tab = row["video_impression__tab"]
        val = row["impressions"]
        return _final(f"Tab {tab} [q:{qid}:0:video_impression__tab] 的曝光次数为 {val} 次 [q:{qid}:0:impressions]。")

    client = FakeClient([
        _tool_call("list_metrics", {}, "c1"),
        _tool_call("query_metrics", {"metrics": ["impressions"], "group_by": ["video_impression__tab"],
                                     "order_by": [{"metric": "impressions", "desc": True}], "limit": 2}, "c2"),
        final_from_tool,
    ])
    agent = MetaLensAgent(client, domain="video")
    try:
        result = agent.ask("曝光最多的 Tab 是哪个？")
    finally:
        agent.close()
    assert result["verified"] is True and result["uses_llm"] is True
    assert result["steps"] == 3 and result["query_count"] == 1
    assert "[q:" in result["answer"]
    assert [t.get("tool") for t in result["trace"] if t.get("tool")] == ["list_metrics", "query_metrics"]


def test_llm_agent_recovers_from_tool_error_and_bad_dimension():
    def final_from_tool(messages):
        payload = _last_tool_payload(messages)
        qid = payload["query_id"]
        return _final(f"曝光最多的 Tab 曝光次数为 {payload['rows'][0]['impressions']} 次 [q:{qid}:0:impressions]。")

    client = FakeClient([
        # first attempt: wrong metric -> tool returns error with available_metrics
        _tool_call("query_metrics", {"metrics": ["no_such_metric"], "group_by": ["video_impression__tab"]}, "c1"),
        # second attempt: wrong dimension form -> tool returns error with available_dimensions
        _tool_call("query_metrics", {"metrics": ["impressions"], "group_by": ["tab"]}, "c2"),
        # third attempt: correct
        _tool_call("query_metrics", {"metrics": ["impressions"], "group_by": ["video_impression__tab"],
                                     "order_by": [{"metric": "impressions", "desc": True}], "limit": 1}, "c3"),
        final_from_tool,
    ])
    agent = MetaLensAgent(client, domain="video")
    try:
        result = agent.ask("曝光最多的 Tab 曝光次数是多少？")
    finally:
        agent.close()
    assert result["verified"] is True
    errors = [t for t in result["trace"] if "error" in t]
    assert len(errors) == 2
    assert "available_metrics" in errors[0]["error"]
    assert "available_dimensions" in errors[1]["error"]
    assert any(t.get("query_id") for t in result["trace"])


def test_llm_agent_feeds_verifier_failure_back_to_model():
    def query_then_bad_then_good(messages):
        if len(messages) == 2:
            return _tool_call("query_metrics", {"metrics": ["impressions"], "group_by": ["video_impression__tab"],
                                                 "order_by": [{"metric": "impressions", "desc": True}], "limit": 1}, "c1")
        payload = _last_tool_payload(messages)
        qid = payload["query_id"]
        # check whether verifier feedback has been appended
        feedback = [m for m in messages if m.get("role") == "user" and "未通过数字引用校验" in m.get("content", "")]
        if not feedback:
            return _final("曝光最多的是 Tab 5，共 999 次。")
        return _final(f"曝光最多的是 {payload['rows'][0]['impressions']} 次 [q:{qid}:0:impressions]。")

    client = FakeClient([
        lambda m: query_then_bad_then_good(m),
        lambda m: query_then_bad_then_good(m),
        lambda m: query_then_bad_then_good(m),
    ])
    agent = MetaLensAgent(client, domain="video")
    try:
        result = agent.ask("曝光最多的是多少次？")
    finally:
        agent.close()
    assert result["verified"] is True
    finals = [t for t in result["trace"] if "final_answer" in t]
    assert len(finals) == 2 and finals[0]["verified"] is False and finals[1]["verified"] is True


def test_llm_agent_gives_up_after_max_steps():
    client = FakeClient([_final("没有引用的数字 123。")] * 3)
    agent = MetaLensAgent(client, domain="video", max_steps=3)
    try:
        result = agent.ask("随便问")
    finally:
        agent.close()
    assert result["verified"] is False
    assert result["steps"] == 3


def test_bfcl_schema_conversion_and_case_loading():
    assert bfcl_eval.normalize_type("dict") == "object"
    assert bfcl_eval.normalize_type("float") == "number"
    assert bfcl_eval.normalize_type("String") == "string"
    schema = bfcl_eval.normalize_schema({"type": "dict", "properties": {
        "a": {"type": "float", "optional": True, "default": 1},
        "b": {"type": "array", "items": {"type": "integer"}},
    }, "required": ["a"]})
    assert schema["type"] == "object" and schema["properties"]["a"] == {"type": "number"}
    assert schema["properties"]["b"]["items"] == {"type": "integer"}
    tools = bfcl_eval.to_openai_tools([{"name": "spotify.play", "description": "play",
                                        "parameters": {"type": "dict", "properties": {}}}])
    assert tools[0]["function"]["name"] == "spotify_play"

    cases = bfcl_eval.load_cases(bfcl_eval.DEFAULT_DATA, "simple_python", 2)
    assert len(cases) == 2 and cases[0]["ground_truth"] is not None
    assert bfcl_eval.extract_query(cases[0]["question"])
    irr = bfcl_eval.load_cases(bfcl_eval.DEFAULT_DATA, "irrelevance", 2)
    assert irr[0]["ground_truth"] is None
    verdict = bfcl_eval.grade_case(irr[0], [], "fake-model", None, None)
    assert verdict["valid"] is True
    verdict = bfcl_eval.grade_case(irr[0], [{"name": "f", "args": {}}], "fake-model", None, None)
    assert verdict["valid"] is False
    assert bfcl_eval.to_js_literal(True) == "true"
