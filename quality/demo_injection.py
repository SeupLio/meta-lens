"""Demonstrate that five bad-data classes are blocked by executable contracts."""
from __future__ import annotations

import json

import duckdb

from quality.contracts import ContractError, gate, run_contract


def main() -> int:
    con = duckdb.connect()
    contract = {"table": "events", "checks": [
        {"name": "volume", "type": "row_count_min", "min": 10},
        {"name": "pk", "type": "unique", "columns": ["id"]},
        {"name": "nulls", "type": "null_rate_max", "column": "value", "max": 0.1},
        {"name": "range", "type": "range", "column": "value", "min": 0, "max": 100},
        {"name": "drift", "type": "mean_shift_max", "column": "value",
         "baseline_mean": 4.5, "max_shift": 8.67},
    ]}
    cases = {
        "row_drop": [(i, i) for i in range(5)],
        "duplicate_pk": [(i, i) for i in range(10)] + [(0, 0)],
        "null_spike": [(i, None if i < 5 else i) for i in range(10)],
        "out_of_range": [(i, 101 if i == 0 else i) for i in range(10)],
        "distribution_drift": [(i, 50 + i % 2) for i in range(10)],
    }
    results = {}
    for name, rows in cases.items():
        con.execute("CREATE OR REPLACE TABLE events(id INTEGER, value INTEGER)")
        con.executemany("INSERT INTO events VALUES (?, ?)", rows)
        result = run_contract(con, contract)
        blocked = not result["ok"]
        results[name] = {"blocked": blocked, "checks": result["checks"]}
    out = {"cases": results, "all_blocked": all(v["blocked"] for v in results.values())}
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if out["all_blocked"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
