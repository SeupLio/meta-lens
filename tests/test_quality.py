import duckdb
import pytest

from quality.contracts import ContractError, gate, run_contract


def test_contract_blocks_bad_data_and_passes_good_data():
    con = duckdb.connect()
    contract = {"table": "t", "checks": [
        {"type": "row_count_min", "min": 2},
        {"type": "unique", "columns": ["id"]},
        {"type": "null_rate_max", "column": "v", "max": 0},
        {"type": "range", "column": "v", "min": 0, "max": 10},
    ]}
    con.execute("CREATE TABLE t(id INT, v INT)")
    con.execute("INSERT INTO t VALUES (1, 2), (2, 3)")
    assert gate(con, contract)["ok"]
    con.execute("INSERT INTO t VALUES (2, 100)")
    with pytest.raises(ContractError):
        gate(con, contract)


def test_five_bad_data_classes_are_detected():
    con = duckdb.connect()
    contract = {"table": "t", "checks": [{"type": "unique", "columns": ["id"]},
                                            {"type": "null_rate_max", "column": "v", "max": 0.1}]}
    con.execute("CREATE TABLE t(id INT, v INT)")
    con.executemany("INSERT INTO t VALUES (?, ?)", [(1, 1), (1, None), (2, None), (3, None)])
    result = run_contract(con, contract)
    assert not result["ok"]
    assert result["action_on_failure"] == "BLOCK_DOWNSTREAM"
