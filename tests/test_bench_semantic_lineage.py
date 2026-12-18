import json
import sys

import duckdb
import pytest

from bench import semantic_differential
from bench.lineage_baselines import collect_baselines, extract_native
from bench.metricflow_reference import (
    MetricFlowCommandAdapter,
    ReferenceError,
    check_coverage,
    export_template,
    load_manifest,
)
from semantic.schema import MetricQuery


def _reference(query_id, parameters, suffix=""):
    # Test fixture only: production references must come from real MetricFlow.
    return {"query_id": query_id + suffix, "parameters": parameters,
            "reference_sql": "SELECT 1 AS m", "generated_by": "test-fixture"}


def test_minimization_reexecutes_group_where_time_and_final_candidate(monkeypatch):
    con = duckdb.connect(":memory:")
    con.execute("CREATE TABLE t AS SELECT 1 AS a")
    payload = {"metrics": ["m"], "group_by": ["t__a"],
               "where": [{"dim": "t__a", "op": "eq", "value": 1}],
               "time": {"dimension": "t__day", "grain": "day", "start": "2024-01-01"}}

    class Compiler:
        def compile(self, query, dialect):
            assert isinstance(query, MetricQuery)
            assert dialect == "duckdb"
            return "SELECT 2 AS m"

    executed = []
    original_execute = semantic_differential._execute

    def recording_execute(connection, sql):
        executed.append(sql)
        return original_execute(connection, sql)

    monkeypatch.setattr(semantic_differential, "_execute", recording_execute)
    result = semantic_differential._minimize_mismatch(
        con, Compiler(), "game:0", payload,
        lambda qid, params, suffix: _reference(qid, params, suffix),
    )

    assert result["status"] == "minimized"
    assert result["minimal"] is True
    assert result["candidate"] == {"metrics": ["m"]}
    removed = [stage["stage"] for stage in result["minimize_stages"] if stage.get("removed")]
    assert "remove_group_by[0]" in removed
    assert "remove_where[0]" in removed
    assert "remove_time" in removed
    for stage in result["minimize_stages"]:
        assert stage["re_executed"] is True
        assert stage["meta_lens_sql"] in executed
    assert result["minimize_stages"][-1]["stage"] == "final_verify"
    assert result["candidate_sql"] == result["minimize_stages"][-1]["meta_lens_sql"]
    assert executed.count(result["candidate_sql"]) >= 2  # deletion + final verification
    con.close()


def test_minimization_restores_constraint_when_removal_matches():
    con = duckdb.connect(":memory:")
    payload = {"metrics": ["m"], "group_by": ["t__a"],
               "where": [{"dim": "t__a", "op": "not_null"}],
               "time": {"dimension": "t__day", "grain": "day", "start": "2024-01-01"}}

    class Compiler:
        def compile(self, query, dialect):
            return "SELECT 2 AS m" if query.where else "SELECT 1 AS m"

    result = semantic_differential._minimize_mismatch(
        con, Compiler(), "game:1", payload,
        lambda qid, params, suffix: _reference(qid, params, suffix),
    )
    assert result["status"] == "minimized"
    assert result["candidate"]["where"] == payload["where"]
    assert result["candidate"].get("group_by", []) == []
    assert "time" not in result["candidate"]
    where_stage = next(s for s in result["minimize_stages"] if s["stage"] == "remove_where[0]")
    assert where_stage["re_executed"] is True
    assert where_stage["outcome"] == "match"
    assert where_stage["kept"] is False
    con.close()


def test_minimization_without_reduced_reference_is_not_minimal():
    con = duckdb.connect(":memory:")
    payload = {"metrics": ["m"], "group_by": ["t__a"]}

    class Compiler:
        def compile(self, query, dialect):
            return "SELECT 2 AS m"

    result = semantic_differential._minimize_mismatch(
        con, Compiler(), "game:2", payload,
        lambda qid, params, suffix: _reference(qid, params, suffix) if not suffix else None,
    )
    assert result["status"] == "inconclusive"
    assert result["minimal"] is False
    assert result["candidate"] == payload
    assert any(s["outcome"] == "reference_unavailable" and not s["re_executed"]
               for s in result["minimize_stages"])
    con.close()


def test_metricflow_manifest_rejects_missing_fields_and_checks_coverage(tmp_path):
    path = tmp_path / "references.jsonl"
    queries = [("game:0", {"metrics": ["m"]})]
    row = {"query_id": "game:0", "parameters": {"metrics": ["m"]}, "reference_sql": "SELECT 1 AS m"}
    path.write_text(json.dumps(row) + "\n", encoding="utf-8")
    records = load_manifest(path)
    assert check_coverage(records, queries)["coverage"] == 1.0

    row.pop("reference_sql")
    path.write_text(json.dumps(row) + "\n", encoding="utf-8")
    with pytest.raises(ReferenceError, match="missing fields: reference_sql"):
        load_manifest(path)

    row["reference_sql"] = "SELECT 1 AS m"
    row["parameters"] = {"metrics": ["other"]}
    coverage = check_coverage({"game:0": row}, queries)
    assert coverage["coverage"] == 0.0
    assert coverage["parameter_mismatch_query_ids"] == ["game:0"]

    template = tmp_path / "template.jsonl"
    export_template(template, queries)
    with pytest.raises(ReferenceError, match="reference_sql"):
        load_manifest(template)


def test_metricflow_command_adapter_requires_exact_echo():
    script = (
        "import json,sys; r=json.load(sys.stdin); "
        "print(json.dumps(dict(r, reference_sql='SELECT 1 AS m', generated_by='dbt-metricflow')))"
    )
    params = {"metrics": ["m"]}
    adapter = MetricFlowCommandAdapter([sys.executable, "-c", script])
    assert adapter.reference("game:0", params)["reference_sql"] == "SELECT 1 AS m"

    wrong_echo = script.replace("dict(r,", "dict(r, query_id='wrong',")
    with pytest.raises(ReferenceError, match="does not match request"):
        MetricFlowCommandAdapter([sys.executable, "-c", wrong_echo]).reference("game:0", params)


def test_result_comparison_is_order_and_numeric_type_insensitive():
    left = [{"day": "2024-01-01", "m": 1}, {"day": "2024-01-02", "m": 2.0}]
    right = [{"m": 2, "day": "2024-01-02"}, {"m": 1.0, "day": "2024-01-01"}]
    assert semantic_differential._result_equal(left, right)
    assert not semantic_differential._result_equal(left, right[:1])
    assert not semantic_differential._result_equal(left, [{"day": "2024-01-01", "m": 1},
                                                         {"day": "2024-01-02", "m": 2.001}])


def test_native_lineage_outputs_perturbation_compatible_edges():
    schema = {"t": {"a": "INT", "b": "INT"}}
    sql = "SELECT a, b + 1 AS c FROM t WHERE a > 0"
    edges = extract_native(sql, schema, "duckdb")
    assert ("t", "a", "a") in edges
    assert ("t", "b", "c") in edges
    # sqlglot baseline carries projected data-flow edges, not WHERE control edges.
    assert ("t", "a", "c") not in edges
    assert all(len(edge) == 3 for edge in edges)


def test_optional_lineage_adapters_are_explicitly_unavailable(monkeypatch):
    monkeypatch.setitem(sys.modules, "sqllineage", None)
    monkeypatch.setitem(sys.modules, "openlineage_sql", None)
    result = collect_baselines("SELECT a FROM t", {"t": {"a": "INT"}})
    assert result["providers"]["sqlglot"]["status"] == "available"
    assert result["providers"]["sqlglot"]["edges"] == [["t", "a", "a"]]
    assert result["providers"]["sqllineage"]["status"] == "unavailable"
    assert result["providers"]["sqllineage"]["edges"] == []
    assert "not installed" in result["providers"]["sqllineage"]["reason"]
    assert result["providers"]["openlineage"]["status"] == "unavailable"
    assert "not installed" in result["providers"]["openlineage"]["reason"]
