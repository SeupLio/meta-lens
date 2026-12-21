"""Offline tests for tool-calling data prep, local model parsing and GRPO rewards."""
from __future__ import annotations

import json

from agent.local_model import parse_tool_calls
from training.nl2mql.dataset import _RewardAdapter, build_examples, system_prompt
from training.nl2mql.reward import reward as mql_reward
from training.toolcall.data import decontaminate, normalize_tools, parse_call_text, parse_toolace_tools
from training.toolcall.reward import score_calls, toolcall_reward


def test_parse_tool_calls_json_tags_and_bare_json():
    text = '<tool_call>\n{"name": "get_weather", "arguments": {"city": "Paris"}}\n</tool_call>'
    calls = parse_tool_calls(text)
    assert calls == [{"name": "get_weather", "args": {"city": "Paris"}}]
    bare = '{"name": "add", "arguments": {"a": 1, "b": 2}}'
    assert parse_tool_calls(bare)[0]["args"] == {"a": 1, "b": 2}
    two = ('<tool_call>{"name":"a","arguments":{}}</tool_call>'
           '<tool_call>{"name":"b","arguments":{"x":1}}</tool_call>')
    assert [c["name"] for c in parse_tool_calls(two)] == ["a", "b"]


def test_parse_tool_calls_qwen35_xml_format():
    text = (
        "<tool_call>\n<function=get_weather>\n<parameter=city>\nParis\n</parameter>\n"
        "<parameter=days>\n3\n</parameter>\n</function>\n</tool_call>"
    )
    calls = parse_tool_calls(text)
    assert calls == [{"name": "get_weather", "args": {"city": "Paris", "days": 3}}]


def test_toolace_tool_and_call_parsing():
    system = (
        "Here is a list of functions in JSON format that you can invoke:\n"
        '[{"name": "Market Trends API", "description": "d", "parameters": {"type": "dict", '
        '"properties": {"country": {"type": "str"}}, "required": ["country"]}}]. \nShould you decide'
    )
    tools = parse_toolace_tools(system)
    assert tools[0]["function"]["name"] == "Market_Trends_API"
    assert tools[0]["function"]["parameters"]["type"] == "object"
    calls = parse_call_text('[Market_Trends_API(country="us"), other(x=1)]', {"Market_Trends_API", "other"})
    assert calls == [
        {"name": "Market_Trends_API", "arguments": {"country": "us"}},
        {"name": "other", "arguments": {"x": 1}},
    ]
    assert parse_call_text("not a call", set()) is None
    raw = [{"name": "f", "description": "", "parameters": {"type": "list"}}]
    norm = normalize_tools(raw)
    assert norm[0]["function"]["parameters"] == {"type": "object", "properties": {}}


def test_toolcall_reward_exact_nocall_and_wrong_call():
    gold = [{"name": "get_weather", "arguments": {"city": "Paris"}}]
    ok, _ = toolcall_reward('<tool_call>{"name":"get_weather","arguments":{"city":"Paris"}}</tool_call>', gold, "call")
    assert ok >= 1.1
    no_call, detail = toolcall_reward("Sorry, I cannot help.", gold, "call")
    assert no_call == 0.0 and detail["outcome"] == "no_call"
    wrong, _ = toolcall_reward('<tool_call>{"name":"other","arguments":{"city":"Paris"}}</tool_call>', gold, "call")
    assert wrong < 0.5
    nocall_ok, _ = toolcall_reward("I cannot answer that.", [], "nocall")
    nocall_bad, _ = toolcall_reward('<tool_call>{"name":"x","arguments":{}}</tool_call>', [], "nocall")
    assert nocall_ok == 1.0 and nocall_bad < 0
    assert score_calls([{"name": "get_weather", "args": {"city": "Paris"}}], gold)["exact"] is True


def test_decontamination_drops_overlap():
    bfcl = [{"messages": [{"role": "user", "content": "what is the weather in paris today please"}]}]
    grams = __import__("training.toolcall.data", fromlist=["_ngrams"])._ngrams(bfcl[0]["messages"][0]["content"])
    rows = [
        {"messages": [{"role": "user", "content": "what is the weather in paris today please"}]},
        {"messages": [{"role": "user", "content": "compute the derivative of x squared"}]},
    ]
    kept, stats = decontaminate(rows, grams)
    assert stats["dropped_overlap"] == 1 and len(kept) == 1


def test_nl2mql_dataset_examples_and_reward(tmp_path):
    from semantic.loader import load_domain

    graph = load_domain("video")
    examples = build_examples("video", graph, {
        "overall": ["{md}是多少？"], "by_dim": ["按{dd}分组，{md}是多少？"],
        "topk": ["{dd}中 {mn} 前 {k} 个"], "filter": ["{dd}={v} 的 {md}"],
        "time": ["{start} 到 {end} 的 {mn}"],
    }, ["impressions", "ctr"], seed=1)
    assert any(e["template"] == "topk" for e in examples)
    assert all("query" in e and "question" in e for e in examples)
    assert "impressions" in system_prompt("video", graph)
    adapter = _RewardAdapter(str(__import__("pathlib").Path(__file__).resolve().parents[1] / "data" / "sample" / "lake.duckdb"))
    try:
        ex = next(e for e in examples if e["template"] == "by_dim" and e["query"]["metrics"] == ["impressions"])
        gold_text = json.dumps(ex["query"], ensure_ascii=False)
        rows = adapter.execute_sync(adapter.compile(__import__("semantic.schema", fromlist=["MetricQuery"]).MetricQuery.model_validate(ex["query"])))
        out = mql_reward(gold_text, ex["query"], rows, adapter)
        assert out.reward == 1.1 and out.error_type is None
        wrong = mql_reward('{"metrics":["clicks"]}', ex["query"], rows, adapter)
        assert wrong.error_type == "metric_wrong"
    finally:
        adapter.close()
