"""YAML-driven data contracts executed through a DB-API connection."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml


class ContractError(RuntimeError):
    pass


def load_contract(path: str | Path) -> dict[str, Any]:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not data.get("table") or not data.get("checks"):
        raise ContractError("contract requires table and checks")
    return data


def run_contract(con, contract: dict[str, Any]) -> dict:
    """Run checks. A failed contract must stop downstream consumers."""
    table = contract["table"]
    results = []
    for check in contract["checks"]:
        kind = check["type"]
        if kind == "row_count_min":
            value = con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            ok = value >= check["min"]
            detail = {"actual": value, "min": check["min"]}
        elif kind == "unique":
            cols = ", ".join(check["columns"])
            value = con.execute(f"SELECT COUNT(*) - COUNT(DISTINCT ({cols})) FROM {table}").fetchone()[0]
            ok = value == 0
            detail = {"duplicates": value}
        elif kind == "null_rate_max":
            col = check["column"]
            value = con.execute(f"SELECT AVG(CASE WHEN {col} IS NULL THEN 1.0 ELSE 0.0 END) FROM {table}").fetchone()[0]
            ok = value is not None and value <= check["max"]
            detail = {"actual": value, "max": check["max"]}
        elif kind == "range":
            col = check["column"]
            value = con.execute(f"SELECT COUNT(*) FROM {table} WHERE {col} NOT BETWEEN ? AND ? OR {col} IS NULL",
                                [check["min"], check["max"]]).fetchone()[0]
            ok = value == 0
            detail = {"violations": value, "min": check["min"], "max": check["max"]}
        elif kind == "freshness_days_max":
            col = check["column"]
            value = con.execute(f"SELECT DATE_DIFF('day', MAX({col}), CURRENT_DATE) FROM {table}").fetchone()[0]
            ok = value is not None and value <= check["max"]
            detail = {"age_days": value, "max": check["max"]}
        elif kind == "mean_shift_max":
            col = check["column"]
            value = con.execute(f"SELECT AVG({col}) FROM {table}").fetchone()[0]
            shift = abs(float(value) - float(check["baseline_mean"])) if value is not None else float("inf")
            ok = shift <= check["max_shift"]
            detail = {"actual_mean": value, "baseline_mean": check["baseline_mean"],
                      "shift": shift, "max_shift": check["max_shift"]}
        else:
            raise ContractError(f"unsupported check: {kind}")
        results.append({"name": check.get("name", kind), "type": kind, "ok": bool(ok), **detail})
    return {"table": table, "ok": all(r["ok"] for r in results), "checks": results,
            "action_on_failure": "BLOCK_DOWNSTREAM"}


def gate(con, contract: dict[str, Any]) -> dict:
    result = run_contract(con, contract)
    if not result["ok"]:
        raise ContractError(f"data contract blocked {contract['table']}: {result['checks']}")
    return result
