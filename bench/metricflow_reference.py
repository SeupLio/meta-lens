"""Validate caller-supplied, real dbt MetricFlow reference SQL.

This module never compiles MetricQL or fabricates reference SQL. A manifest is
JSONL with one object per line and the required fields ``query_id`` (str),
``parameters`` (object containing the MetricQL query) and ``reference_sql``
(non-empty SQL). ``generated_by`` / ``metricflow_version`` / ``dbt_project``
are optional provenance fields. Use :func:`export_template` to create an empty
shell for a real dbt MetricFlow exporter; blank SQL is intentionally invalid.

Optional command adapter contract
---------------------------------
``--mf-command COMMAND`` accepts a shell-tokenized executable prefix. For each
request the adapter is run once with JSON on stdin::

    {"query_id": "game:0", "parameters": {"metrics": ["picks"], ...}}

It must exit zero and return exactly one JSON object on stdout::

    {"query_id": "game:0", "parameters": {"metrics": ["picks"], ...},
     "reference_sql": "SELECT ...", "generated_by": "dbt-metricflow"}

The echoed query_id and parameters must match the request. The caller is
responsible for configuring and invoking a real dbt MetricFlow project. The
adapter only transports that output; it does not install dbt/MetricFlow or
synthesize SQL. A command adapter is also needed for minimized queries because
reduced queries need references generated for those exact parameters.
"""
from __future__ import annotations

import argparse
import json
import shlex
import subprocess
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

REQUIRED_FIELDS = ("query_id", "parameters", "reference_sql")


class ReferenceError(ValueError):
    """A reference manifest or adapter response violates the contract."""


def validate_reference(item: Mapping[str, Any], *, source: str = "manifest") -> dict[str, Any]:
    """Return a normalized record, rejecting missing/invalid required fields."""
    if not isinstance(item, Mapping):
        raise ReferenceError(f"{source}: reference must be a JSON object")
    missing = [key for key in REQUIRED_FIELDS if key not in item]
    if missing:
        raise ReferenceError(f"{source}: missing fields: {', '.join(missing)}")
    qid, params, sql = item["query_id"], item["parameters"], item["reference_sql"]
    if not isinstance(qid, str) or not qid.strip():
        raise ReferenceError(f"{source}: query_id must be a non-empty string")
    if not isinstance(params, Mapping):
        raise ReferenceError(f"{source}: {qid}: parameters must be an object")
    if not isinstance(sql, str) or not sql.strip():
        raise ReferenceError(f"{source}: {qid}: reference_sql must be non-empty real MetricFlow SQL")
    record = {key: item[key] for key in REQUIRED_FIELDS}
    record["query_id"] = qid
    record["parameters"] = dict(params)
    record["reference_sql"] = sql
    for key in ("generated_by", "metricflow_version", "dbt_project"):
        if key in item:
            record[key] = item[key]
    try:
        json.dumps(record["parameters"], allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ReferenceError(f"{source}: {qid}: parameters must be JSON-serializable") from exc
    return record


def load_manifest(path: str | Path) -> dict[str, dict[str, Any]]:
    """Load and strictly validate a JSONL reference manifest."""
    records: dict[str, dict[str, Any]] = {}
    for lineno, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            raw = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ReferenceError(f"{path}:{lineno}: invalid JSON: {exc.msg}") from exc
        record = validate_reference(raw, source=f"{path}:{lineno}")
        qid = record["query_id"]
        if qid in records:
            raise ReferenceError(f"{path}:{lineno}: duplicate query_id {qid!r}")
        records[qid] = record
    return records


def check_coverage(
    records: Mapping[str, Mapping[str, Any]],
    queries: Iterable[tuple[str, Mapping[str, Any]]],
) -> dict[str, Any]:
    """Check exact query-id and parameter coverage; mismatches are not matches."""
    expected: dict[str, Mapping[str, Any]] = {}
    for qid, params in queries:
        if not isinstance(qid, str) or not qid.strip():
            raise ReferenceError("expected query_id must be a non-empty string")
        if not isinstance(params, Mapping):
            raise ReferenceError(f"{qid}: expected parameters must be an object")
        if qid in expected:
            raise ReferenceError(f"duplicate expected query_id {qid!r}")
        expected[qid] = dict(params)
    missing = sorted(set(expected) - set(records))
    unexpected = sorted(set(records) - set(expected))
    mismatched = sorted(qid for qid in set(expected) & set(records)
                        if dict(records[qid].get("parameters", {})) != expected[qid])
    valid = sorted(set(expected) - set(missing) - set(mismatched))
    total = len(expected)
    return {
        "total": total,
        "validated": len(valid),
        "coverage": len(valid) / total if total else None,
        "missing_query_ids": missing,
        "unexpected_query_ids": unexpected,
        "parameter_mismatch_query_ids": mismatched,
        "valid_query_ids": valid,
        "complete": not missing and not unexpected and not mismatched,
    }


def export_template(
    path: str | Path,
    queries: Iterable[tuple[str, Mapping[str, Any]]],
) -> dict[str, Any]:
    """Write a JSONL shell with blank SQL, to be filled by a real MF exporter."""
    rows = [{"query_id": qid, "parameters": dict(params), "reference_sql": ""}
            for qid, params in queries]
    for row in rows:
        if not isinstance(row["query_id"], str) or not row["query_id"].strip():
            raise ReferenceError("template query_id must be a non-empty string")
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("".join(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n" for row in rows),
                   encoding="utf-8")
    return {"path": str(out), "queries": len(rows),
            "note": "reference_sql is blank by design; fill it with real dbt MetricFlow output."}


class MetricFlowPythonAdapter:
    """In-process adapter backed by the real MetricFlow Python engine.

    Importing MetricFlow is deferred so the rest of the benchmark suite remains
    usable when the optional evaluation environment is not installed.
    """

    def reference(self, query_id: str, parameters: Mapping[str, Any]) -> dict[str, Any]:
        try:
            from scripts.metricflow_adapter import compile_reference
        except ImportError as exc:
            raise ReferenceError(f"MetricFlow Python adapter is unavailable: {exc}") from exc
        return compile_reference(query_id, dict(parameters))


class MetricFlowCommandAdapter:
    """Transport only real reference SQL from a caller-configured MF command."""

    def __init__(self, command: str | Sequence[str], timeout: float = 120.0) -> None:
        self.command = shlex.split(command) if isinstance(command, str) else list(command)
        if not self.command:
            raise ReferenceError("--mf-command must not be empty")
        if timeout <= 0:
            raise ReferenceError("adapter timeout must be positive")
        self.timeout = timeout

    def reference(self, query_id: str, parameters: Mapping[str, Any]) -> dict[str, Any]:
        request = {"query_id": query_id, "parameters": dict(parameters)}
        try:
            proc = subprocess.run(self.command, input=json.dumps(request, ensure_ascii=False),
                                  capture_output=True, text=True, encoding="utf-8",
                                  timeout=self.timeout, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ReferenceError(f"{query_id}: MetricFlow adapter failed: {exc}") from exc
        if proc.returncode != 0:
            raise ReferenceError(f"{query_id}: MetricFlow adapter exited {proc.returncode}: "
                                 f"{proc.stderr.strip()[:1000]}")
        try:
            response = json.loads(proc.stdout)
        except json.JSONDecodeError as exc:
            raise ReferenceError(f"{query_id}: adapter stdout is not one JSON object") from exc
        record = validate_reference(response, source=f"adapter:{query_id}")
        if record["query_id"] != query_id or record["parameters"] != dict(parameters):
            raise ReferenceError(f"{query_id}: adapter response does not match request query/parameters")
        return record


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--manifest", type=Path)
    ap.add_argument("--queries", type=Path, required=True,
                    help="JSONL with query_id and parameters (blank reference_sql is allowed)")
    ap.add_argument("--template", type=Path, help="Export a blank reference template instead")
    ap.add_argument("--out", type=Path, help="Coverage report destination")
    args = ap.parse_args()
    try:
        if args.template:
            result = export_template(args.template, load_queries(args.queries))
        else:
            if not args.manifest:
                ap.error("--manifest is required unless --template is used")
            records = load_manifest(args.manifest)
            result = check_coverage(records, load_queries(args.queries))
            if args.out:
                args.out.parent.mkdir(parents=True, exist_ok=True)
                args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    except ReferenceError as exc:
        ap.error(str(exc))
    print(json.dumps(result, ensure_ascii=False, indent=2))


def load_queries(path: str | Path) -> list[tuple[str, dict[str, Any]]]:
    """Load query shells (query_id + parameters), optionally from a template."""
    out = []
    for lineno, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
            if not isinstance(item, dict):
                raise ReferenceError(f"{path}:{lineno}: query must be an object")
            qid, params = item["query_id"], item["parameters"]
            if not isinstance(qid, str) or not qid.strip():
                raise ReferenceError(f"{path}:{lineno}: invalid query_id")
            if not isinstance(params, dict):
                raise ReferenceError(f"{path}:{lineno}: parameters must be an object")
            out.append((qid, params))
        except (json.JSONDecodeError, KeyError) as exc:
            raise ReferenceError(f"{path}:{lineno}: invalid query: {exc}") from exc
    return out


if __name__ == "__main__":
    main()
