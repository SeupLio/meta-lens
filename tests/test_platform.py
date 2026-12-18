"""Guardrails for the runnable Meta-Lens demo platform.

The platform must be a thin shell over the real libraries: same SQL, same rows,
same contract result, same governed workflow verification. It must also stay
offline, self-contained, and free of hardcoded dynamic counts in the page.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from agent.workflow import answer_metric_question
from semantic.executor import DuckDBExecutor, Ledger, SemanticSession
from semantic.loader import load_domain
from semantic.schema import MetricQuery
from serve.platform import core
from serve.platform.app import Handler, make_server
from serve.platform.page import PAGE


def _request(base: str, path: str, payload: dict | None = None):
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(base + path, data=data, method="GET" if payload is None else "POST",
                                     headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


@pytest.fixture(scope="module")
def live(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("platform")
    server = make_server("127.0.0.1", 0, ledger_path=tmp / "ledger.sqlite")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


def _page_script() -> str:
    match = re.search(r"<script>(.*)</script>", PAGE, re.S)
    assert match, "page has no script block"
    return match.group(1)


def test_platform_query_matches_direct_library_execution(live, tmp_path):
    payload = {"metrics": ["ctr", "impressions"], "group_by": ["video_impression__tab"],
               "order_by": [{"metric": "ctr", "desc": True}], "limit": 5}
    status, api_result = _request(live, "/api/query", {"domain": "video", "query": payload})
    assert status == 200 and api_result["executed"] is True

    session = SemanticSession(load_domain("video"), DuckDBExecutor(core.SAMPLE_DB, read_only=True),
                              Ledger(tmp_path / "direct.sqlite"), "duckdb")
    try:
        direct = session.query(MetricQuery.model_validate(payload))
    finally:
        session.executor.close()
    assert api_result["sql"] == direct.sql
    assert api_result["rows"] == core._jsonable(direct.rows)
    assert api_result["columns"] == list(direct.rows[0])


def test_platform_contract_matches_library_and_blocks_bad_data(live):
    for scenario in core.CONTRACT_SCENARIOS:
        status, api_result = _request(live, "/api/contract", {"scenario": scenario})
        assert status == 200
        assert api_result == core.run_contract_scenario(scenario)
        assert api_result["blocked"] is (scenario != "clean")
    status, result = _request(live, "/api/contract", {"scenario": "row_drop"})
    assert status == 200 and result["action"] == "BLOCK_DOWNSTREAM"


def test_platform_workflow_matches_governed_library_and_is_not_llm(live, tmp_path):
    preset = next(p for p in core.WORKFLOW_PRESETS if p["id"] == "video_impressions_by_tab")
    status, api_result = _request(live, "/api/workflow", {"preset": preset["id"]})
    assert status == 200 and api_result["verified"] is True
    assert api_result["uses_llm"] is False
    assert api_result["mode"] == "deterministic_governed_workflow"

    session = SemanticSession(load_domain(preset["domain"]), DuckDBExecutor(core.SAMPLE_DB, read_only=True),
                              Ledger(tmp_path / "workflow.sqlite"), "duckdb")
    try:
        direct = answer_metric_question(session, preset["metric"], preset["dims"] or None)
    finally:
        session.executor.close()
    def normalize(text: str) -> str:
        return re.sub(r"\[q:[0-9a-f]+:", "[q:ID:", text)

    assert normalize(api_result["answer"]) == normalize(direct["answer"])
    assert api_result["verified"] == direct["verified"]
    assert api_result["evidence"]["rows"] == core._jsonable(direct["evidence"]["rows"])


def test_platform_query_compiles_other_dialects_without_claiming_execution(live):
    status, result = _request(live, "/api/query", {
        "domain": "video", "dialect": "spark", "query": {"metrics": ["ctr"]},
    })
    assert status == 200 and result["executed"] is False and result["query_id"] is None
    assert "SELECT" in result["sql"].upper() and result["rows"] == []


def test_platform_rejects_bad_input_with_json_400(live):
    for path, payload in [
        ("/api/query", {"domain": "nope", "query": {"metrics": ["ctr"]}}),
        ("/api/query", {"domain": "video", "query": "SELECT * FROM secret"}),
        ("/api/contract", {"scenario": "nope"}),
        ("/api/workflow", {"preset": "nope"}),
    ]:
        status, result = _request(live, path, payload)
        assert status == 400 and result["ok"] is False and result["error"]
    status, result = _request(live, "/api/not-a-route", {})
    assert status == 404 and result["kind"] == "not_found"


def test_platform_meta_reconcile_and_evidence_are_live(live):
    status, meta = _request(live, "/api/meta")
    assert status == 200
    assert meta["metrics_total"] == sum(meta["metrics_by_domain"].values())
    assert meta["sample"]["rows"]["video_impression"] > 0
    assert meta["performance"]["mode_count"] == len(meta["performance"]["modes"])
    assert any(item["id"] == "spark_iceberg" for item in meta["evidence"])
    status, reconcile = _request(live, "/api/reconcile")
    assert status == 200 and reconcile["live_ok"] is True and reconcile["historical_ok"] is True


def test_all_query_presets_execute_and_workflow_presets_verify(live):
    status, meta = _request(live, "/api/meta")
    assert status == 200
    for preset in meta["query_presets"]:
        status, result = _request(live, "/api/query", {"domain": preset["domain"], "query": preset["query"]})
        assert status == 200 and result["executed"] is True and result["row_count"] > 0, preset["id"]
    for preset in meta["workflow_presets"]:
        status, result = _request(live, "/api/workflow", {"preset": preset["id"]})
        assert status == 200 and result["verified"] is True, preset["id"]


def test_page_is_self_contained_and_has_no_hardcoded_dynamic_counts():
    low = PAGE.lower()
    assert "http://" not in low and "https://" not in low
    assert "<script src" not in low and "<link " not in low and "@import" not in low
    for token in ("131/131", "107/107", "1,200", "2,536,810", "72 个"):
        assert token not in PAGE, f"dynamic count hardcoded in page: {token}"


def test_page_script_parses_with_node(tmp_path):
    node = shutil.which("node")
    if not node:
        fallback = Path("C:/Program Files/nodejs/node.exe")
        node = str(fallback) if fallback.exists() else None
    if not node:
        pytest.skip("node not available")
    script = tmp_path / "page.js"
    script.write_text(_page_script(), encoding="utf-8")
    proc = subprocess.run([node, "--check", str(script)], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr


def test_every_dom_id_referenced_by_script_exists():
    ids = set(re.findall(r'id="([^"]+)"', PAGE))
    used = set(re.findall(r"\$\('([^']+)'\)", _page_script()))
    assert used, "script did not reference any DOM id; guard is vacuous"
    assert used <= ids, f"missing DOM ids: {sorted(used - ids)}"


def test_handler_has_real_config_attributes():
    for name in ("db_path", "ledger_path", "page", "verbose"):
        assert name in vars(Handler), f"{name} must be a real class attribute, not an annotation"


def test_impossible_404_still_returns_json_response(live):
    status, body = _request(live, "/api/definitely-not-a-route")
    assert status == 404 and body["kind"] == "not_found"
