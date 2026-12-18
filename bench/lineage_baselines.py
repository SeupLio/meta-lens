"""Reusable parser baselines for ``bench.lineage_perturbation``.

Edges use the perturbation runner's ``(source_table, source_column, dst_column)``
shape, so no change to lineage_perturbation.py is required. SQLglot is native and
required by the project. sqllineage and OpenLineage are optional adapters: when
their packages are absent the result says ``unavailable`` explicitly, never an
empty successful baseline. Optional adapters must expose real column-level
mappings; table-only lineage is not silently converted into column edges.

Usage::

    from bench.lineage_baselines import collect_baselines
    result = collect_baselines(sql, schema, dialect="duckdb")
    predicted = set(map(tuple, result["providers"]["sqlglot"]["edges"]))

Each provider returns ``status`` (available/unavailable/error), ``edges`` and an
optional ``reason``/``error``. The ``sqlglot`` native extractor uses the existing
lineage.extract.column_lineage implementation, including its schema handling.
"""
from __future__ import annotations

import argparse
import json
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from lineage.extract import ColumnEdge, column_lineage

EdgeTuple = tuple[str, str, str]
DEFAULT_PROVIDERS = ("sqlglot", "sqllineage", "openlineage")


def edge_tuples(edges: Iterable[ColumnEdge]) -> list[EdgeTuple]:
    """Convert ColumnEdge objects, preserving the actual SQL output column name."""
    return sorted({(e.src.table, e.src.column, e.dst.column) for e in edges})


def extract_native(
    sql: str,
    schema: dict[str, dict[str, str]],
    dialect: str = "duckdb",
    target: str = "result",
) -> list[EdgeTuple]:
    """Extract native sqlglot lineage in the exact shape perturbation compares.

    ``target`` is an output-table label, not a column name. Passing ``None`` to
    column_lineage retains its real dst.column (alias_or_name) for each SELECT
    output, which is essential when comparing with perturbation result columns.
    """
    return edge_tuples(column_lineage(sql, dialect, schema, target=None))


def _result(provider: str, status: str, edges: list[EdgeTuple] | None = None, **extra: Any) -> dict[str, Any]:
    return {"provider": provider, "status": status, "edges": [list(e) for e in (edges or [])], **extra}


def extract_sqllineage(sql: str, dialect: str = "duckdb") -> list[EdgeTuple]:
    """Adapt sqllineage only where it can faithfully identify a single output.

    sqllineage's source_columns()/target_columns() sets do not encode arbitrary
    projection/expression pairings. Multiple target columns are therefore
    rejected rather than paired by sorted order, which could fabricate edges.
    """
    try:
        from sqllineage.core import LineageRunner
        from sqllineage.core.models import Column, Table
    except ImportError as exc:
        raise LookupError("sqllineage is not installed; no parser baseline was produced") from exc

    runner = LineageRunner(sql, dialect=dialect)
    targets = list(runner.target_columns())
    if len(targets) != 1:
        raise ValueError(f"sqllineage adapter requires exactly one target column, got {len(targets)}; "
                         "refusing to guess source-to-target pairings")
    target = targets[0]
    if not isinstance(target, Column):
        raise ValueError("sqllineage target is not a column")
    edges = set()
    for source in runner.source_columns():
        if not isinstance(source, Column):
            continue
        source_table = source.parent_path
        if isinstance(source_table, Table):
            table = str(source_table)
        else:
            names = [str(part) for part in getattr(source_table, "parts", ()) if str(part)]
            table = ".".join(names) or str(source_table)
        edges.add((table.strip('"`'), source.name.strip('"`'), target.name.strip('"`')))
    return sorted(edges)


def extract_openlineage(
    sql: str,
    dialect: str = "duckdb",
    schema: dict[str, dict[str, str]] | None = None,
) -> list[EdgeTuple]:
    """Adapt openlineage-python + openlineage-sql column-lineage dataset facets."""
    try:
        from openlineage_sql import parse_sql
    except ImportError as exc:
        raise LookupError("OpenLineage SQL parser (openlineage-sql) is not installed; "
                          "no parser baseline was produced") from exc

    metadata = parse_sql(sql, dialect=dialect, schema=schema)
    edges: set[EdgeTuple] = set()
    for dataset in metadata.run_outputs:
        facet = dataset.facets.get("columnLineage")
        if facet is None:
            continue
        inputs = facet.get("fields", {})
        for output_column, info in inputs.items():
            for field in info.get("inputFields", []):
                table = field.get("name") or field.get("namespace") or ""
                column = field.get("field")
                if table and column:
                    edges.add((str(table), str(column), str(output_column)))
    return sorted(edges)


def collect_baselines(
    sql: str,
    schema: dict[str, dict[str, str]],
    dialect: str = "duckdb",
    providers: Sequence[str] = DEFAULT_PROVIDERS,
    target: str = "result",
) -> dict[str, Any]:
    """Run native and optional baselines, retaining explicit availability status."""
    results: dict[str, dict[str, Any]] = {}
    for provider in providers:
        if provider == "sqlglot":
            try:
                results[provider] = _result(provider, "available", extract_native(sql, schema, dialect, target))
            except Exception as exc:  # noqa: BLE001
                results[provider] = _result(provider, "error", error=str(exc))
        elif provider in ("sqllineage", "openlineage"):
            try:
                edges = (extract_sqllineage(sql, dialect) if provider == "sqllineage"
                         else extract_openlineage(sql, dialect, schema))
                results[provider] = _result(provider, "available", edges)
            except LookupError as exc:
                results[provider] = _result(provider, "unavailable", reason=str(exc))
            except Exception as exc:  # noqa: BLE001
                results[provider] = _result(provider, "error", error=str(exc))
        else:
            results[provider] = _result(provider, "unavailable", reason=f"unknown provider {provider!r}")
    return {"sql": sql, "dialect": dialect, "target": target, "providers": results}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--sql", type=Path, help="File containing one SQL statement")
    ap.add_argument("--sql-text")
    ap.add_argument("--schema", type=Path, help="JSON object mapping table names to column types")
    ap.add_argument("--dialect", default="duckdb")
    ap.add_argument("--providers", default=",".join(DEFAULT_PROVIDERS))
    ap.add_argument("--target", default="result")
    ap.add_argument("--out", type=Path)
    args = ap.parse_args()
    if not args.sql and not args.sql_text:
        ap.error("provide --sql or --sql-text")
    sql = args.sql.read_text(encoding="utf-8") if args.sql else args.sql_text
    schema = json.loads(args.schema.read_text(encoding="utf-8")) if args.schema else {}
    result = collect_baselines(sql, schema, args.dialect,
                               [p.strip() for p in args.providers.split(",") if p.strip()], args.target)
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
