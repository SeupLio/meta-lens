"""Real MetricFlow reference-SQL adapter for the archived sample database.

The adapter translates Meta-Lens' semantic graph into a MetricFlow semantic
manifest, asks MetricFlow itself to compile the exact requested query, and
returns the resulting SQL. It never writes reference SQL by hand. Only the
intersection supported by both systems (simple, ratio and derived metrics) is
translated; cumulative, share and retention metrics are intentionally excluded.

Protocol: one JSON object on stdin, one JSON object on stdout. See
``bench.metricflow_reference`` for the transport contract.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from semantic.loader import available_domains, load_domain  # noqa: E402
from semantic.schema import MetricQuery  # noqa: E402

SUPPORTED_TYPES = {"simple", "ratio", "derived"}


def _measure_metric_name(model: str, measure: str) -> str:
    return f"mf__{model}__{measure}"


def _build_manifest(domain: str):
    """Build a MetricFlow manifest from the same YAML definitions used by Meta-Lens."""
    from metricflow_semantic_interfaces.implementations.semantic_manifest import PydanticSemanticManifest
    from metricflow_semantic_interfaces.implementations.semantic_model import PydanticSemanticModel

    graph = load_domain(domain)
    models = []
    for model in graph.models.values():
        schema, table = model.table.removeprefix("lake.").split(".", 1)
        entities = [
            {"name": entity.name, "type": entity.type, "expr": entity.expr}
            for entity in model.entities
        ]
        if not any(entity.type in ("primary", "unique") for entity in model.entities):
            # Meta-Lens permits grain-declared fact tables without a named primary
            # entity. MetricFlow requires one, so add an adapter-local anchor. It
            # is never requested as a group-by and does not change aggregation.
            anchor = {
                "player_match": "match_id",
                "video_impression": "user_id",
                "video_daily": "video_id",
            }[model.name]
            entities.append({"name": model.name, "type": "primary", "expr": anchor})
        dimensions = []
        for dim in model.dimensions:
            if dim.type == "time":
                dimensions.append({
                    "name": dim.name,
                    "type": "time",
                    "type_params": {"time_granularity": "day"},
                    "expr": dim.expr or dim.name,
                    "description": dim.description or None,
                })
            else:
                dimensions.append({
                    "name": dim.name,
                    "type": "categorical",
                    "expr": dim.expr or dim.name,
                    "description": dim.description or None,
                })
        models.append(PydanticSemanticModel.parse_obj({
            "name": model.name,
            "description": model.description or None,
            "node_relation": {"schema_name": schema, "alias": table},
            "primary_entity": None,
            "entities": entities,
            "dimensions": dimensions,
            "measures": [],
        }))

    metrics: list[dict[str, Any]] = []
    measure_refs: set[str] = set()
    for metric in graph.metrics.values():
        if metric.type in SUPPORTED_TYPES:
            measure_refs.update(metric.measure_refs(graph))

    def simple_metric(name: str, ref: str, description: str | None = None) -> dict[str, Any]:
        model_name, measure_name = ref.split(".", 1)
        model = graph.model(model_name)
        measure = model.measure(measure_name)
        time_dim = next((d.name for d in model.dimensions if d.type == "time"), None)
        if time_dim is None:
            raise ValueError(f"{domain}.{ref}: MetricFlow simple metric requires a time dimension")
        # MetricFlow's validated manifest represents COUNT(*) as SUM(1).
        agg = {"avg": "average", "count": "sum"}.get(measure.agg, measure.agg)
        expr = "1" if measure.agg == "count" else measure.expr
        return {
            "name": name,
            "description": description,
            "type": "simple",
            "type_params": {
                "expr": expr,
                "metric_aggregation_params": {
                    "semantic_model": model_name,
                    "agg": agg,
                    "agg_params": None,
                    "agg_time_dimension": time_dim,
                    "non_additive_dimension": None,
                },
            },
            "filter": None,
        }

    # Helpers make ratio inputs explicit and avoid ambiguous measure names across models.
    for ref in sorted(measure_refs):
        model_name, measure_name = ref.split(".", 1)
        metrics.append(simple_metric(_measure_metric_name(model_name, measure_name), ref))

    for metric in graph.metrics.values():
        if metric.type not in SUPPORTED_TYPES:
            continue
        if metric.type == "simple":
            metrics.append(simple_metric(metric.name, metric.measure, metric.description or None))
        elif metric.type == "ratio":
            num_model, num_name = metric.numerator.split(".", 1)
            den_model, den_name = metric.denominator.split(".", 1)
            metrics.append({
                "name": metric.name,
                "description": metric.description or None,
                "type": "ratio",
                "type_params": {
                    "numerator": {"name": _measure_metric_name(num_model, num_name)},
                    "denominator": {"name": _measure_metric_name(den_model, den_name)},
                },
                "filter": None,
            })
        elif metric.type == "derived":
            refs = metric.depends_on()
            expr = metric.expr or ""
            for ref in refs:
                expr = expr.replace("{" + ref + "}", ref)
            metrics.append({
                "name": metric.name,
                "description": metric.description or None,
                "type": "derived",
                "type_params": {
                    "expr": expr,
                    "metrics": [{"name": ref} for ref in refs],
                },
                "filter": None,
            })

    return PydanticSemanticManifest.parse_obj({
        "semantic_models": models,
        "metrics": metrics,
        "project_configuration": {
            "time_spine_table_configurations": [{
                "location": "dwd.time_spine",
                "column_name": "date_day",
                "grain": "day",
            }],
        },
        "saved_queries": [],
    })


def _sql_literal(value: Any) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, (dt.date, dt.datetime)):
        return "'" + value.isoformat() + "'"
    return "'" + str(value).replace("'", "''") + "'"


class _ExplainOnlyDuckDBClient:
    """Minimal SqlClient used by MetricFlow's explain path.

    Query compilation needs the DuckDB renderer. Execution is deliberately not
    used here: the differential runner executes both SQL strings on the same
    read-only DuckDB connection.
    """
    sql_engine_type = None

    def __init__(self) -> None:
        from metricflow.protocols.sql_client import SqlEngine
        from metricflow.sql.render.duckdb_renderer import DuckDbSqlPlanRenderer

        self.sql_engine_type = SqlEngine.DUCKDB
        self.sql_plan_renderer = DuckDbSqlPlanRenderer()

    def query(self, stmt, sql_bind_parameter_set=None):
        raise NotImplementedError("The reference adapter uses MetricFlow explain, not execution")

    def execute(self, stmt, sql_bind_parameter_set=None):
        raise NotImplementedError("The reference adapter uses MetricFlow explain, not execution")

    def dry_run(self, stmt, sql_bind_parameter_set=None):
        return None

    def close(self):
        return None

    def render_bind_parameter_key(self, bind_parameter_key: str) -> str:
        return "$" + bind_parameter_key


def _inline_bind_parameters(sql: str, statement) -> str:
    params = statement.bind_parameter_set.param_dict
    if not params:
        return sql
    for key, value in params.items():
        sql = sql.replace("$" + key, _sql_literal(value))
    if re.search(r"\$[A-Za-z_][A-Za-z0-9_]*", sql):
        raise ValueError("Unresolved MetricFlow bind parameter in generated SQL")
    return sql


def _infer_domain(metric_names: list[str]) -> str:
    matches = [domain for domain in available_domains()
               if all(load_domain(domain).has_metric(name) for name in metric_names)]
    if len(matches) != 1:
        raise ValueError(f"Cannot infer one domain for metrics {metric_names}; matches={matches}")
    return matches[0]


def compile_reference(query_id: str, parameters: dict[str, Any]) -> dict[str, Any]:
    from importlib.metadata import version

    from metricflow.engine.metricflow_engine import MetricFlowEngine, MetricFlowQueryRequest
    from metricflow_semantics.model.semantic_manifest_lookup import SemanticManifestLookup

    query = MetricQuery.model_validate(parameters)
    domain = _infer_domain(query.metrics)
    manifest = _build_manifest(domain)
    engine = MetricFlowEngine(SemanticManifestLookup(manifest), _ExplainOnlyDuckDBClient())

    group_by = list(query.group_by)
    if query.time:
        group_by.append(f"{query.time.dimension}__{query.time.grain}")
    where: list[str] = []
    for item in query.where:
        if item.op == "not_null":
            where.append(f"{item.dim} IS NOT NULL")
        elif item.op == "is_null":
            where.append(f"{item.dim} IS NULL")
        elif item.op in ("eq", "ne", "gt", "gte", "lt", "lte"):
            operator = {"eq": "=", "ne": "!=", "gt": ">", "gte": ">=", "lt": "<", "lte": "<="}[item.op]
            where.append(f"{item.dim} {operator} {_sql_literal(item.value)}")
        elif item.op in ("in", "not_in"):
            values = item.value if isinstance(item.value, list) else [item.value]
            operator = "IN" if item.op == "in" else "NOT IN"
            where.append(f"{item.dim} {operator} ({', '.join(_sql_literal(v) for v in values)})")
        else:
            raise ValueError(f"Unsupported filter operator: {item.op}")

    start = dt.datetime.combine(dt.date.fromisoformat(query.time.start), dt.time()) if query.time else None
    # Meta-Lens time.end is an inclusive DATE. MetricFlow constrains the metric
    # time value, so noon on the end date preserves all rows from that date.
    end = dt.datetime.combine(dt.date.fromisoformat(query.time.end), dt.time(12)) if query.time and query.time.end else None
    request = MetricFlowQueryRequest.create(
        metric_names=query.metrics,
        group_by_names=group_by or None,
        where_constraints=where or None,
        time_constraint_start=start,
        time_constraint_end=end,
        limit=query.limit,
    )
    explained = engine.explain(request)
    sql = _inline_bind_parameters(explained.sql_statement.without_descriptions.sql, explained.sql_statement)
    if not sql.strip():
        raise ValueError("MetricFlow returned empty SQL")
    return {
        "query_id": query_id,
        "parameters": parameters,
        "reference_sql": sql,
        "generated_by": "metricflow-python-engine",
        "metricflow_version": version("metricflow"),
        "dbt_project": f"meta-lens-sample/{domain}",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--self-test", action="store_true", help="Compile one fixed query and print SQL")
    args = parser.parse_args()
    if args.self_test:
        record = compile_reference("game:self-test", {"metrics": ["picks"], "group_by": ["hero__primary_attr"]})
        print(json.dumps(record, ensure_ascii=False, indent=2))
        return
    request = json.load(sys.stdin)
    record = compile_reference(request["query_id"], request["parameters"])
    print(json.dumps(record, ensure_ascii=False))


if __name__ == "__main__":
    main()
