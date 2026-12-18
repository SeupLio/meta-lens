"""Freeze the deterministic query set for the real MetricFlow differential.

The query set is intentionally limited to the semantic intersection supported by
both engines: simple, ratio and derived metrics. Every query is archived as
JSONL with an exact query_id and MetricQL payload.
"""
from __future__ import annotations

import json
from pathlib import Path

from semantic.loader import load_domain

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "bench" / "metricflow_queries.jsonl"

CASES = {
    "game": {
        "picks": "hero__primary_attr",
        "wins": "player_match__lane_role",
        "matches": "match__game_mode",
        "active_players": "player_match__region",
        "avg_gpm": "hero__primary_attr",
        "match_count": "match__lobby_type",
        "win_rate": "hero__primary_attr",
        "kda": "player_match__lane_role",
        "kills_per_match": "player_match__region",
        "damage_per_min": "hero__primary_attr",
        "total_play_hours": "player_match__region",
    },
    "video": {
        "impressions": "video__duration_bucket",
        "clicks": "video_impression__tab",
        "active_users": "user__active_degree",
        "avg_watch_ratio": "video__duration_bucket",
        "rand_impressions": "video_impression__is_rand",
        "impressions_dws": None,
        "ctr": "video__duration_bucket",
        "long_view_rate": "video_impression__user_active_degree",
        "like_rate": "video__tag_name",
        "impressions_per_user": "user__active_degree",
        "total_watch_hours": "video__duration_bucket",
    },
}

TIME = {"dimension": None, "grain": "day", "start": "2020-01-01", "end": "2030-12-31"}


def build() -> list[dict]:
    rows: list[dict] = []
    for domain, cases in CASES.items():
        graph = load_domain(domain)
        for metric_name, dimension in cases.items():
            metric = graph.metric(metric_name)
            if metric.type not in ("simple", "ratio", "derived"):
                raise ValueError(f"Unsupported differential metric: {domain}.{metric_name} ({metric.type})")
            source_models = {ref.split(".")[0] for ref in metric.measure_refs(graph)}
            if dimension:
                owner, _ = graph.resolve_dim(dimension)
                for source in source_models:
                    if owner.name != source and graph.many_to_one_path(graph.model(source), owner) is None:
                        raise ValueError(f"Unreachable dimension {dimension} for {domain}.{metric_name}")
            time_dimension = next(
                f"{graph.model(source).name}__{dim.name}"
                for source in sorted(source_models)
                for dim in graph.model(source).dimensions
                if dim.type == "time"
            )
            payloads = [{"metrics": [metric_name], "limit": 1000}]
            if dimension:
                payloads.append({"metrics": [metric_name], "group_by": [dimension], "limit": 1000})
            time_spec = {**TIME, "dimension": time_dimension}
            payloads.append({"metrics": [metric_name], "time": time_spec, "limit": 1000})
            if dimension:
                payloads.append({"metrics": [metric_name], "group_by": [dimension], "time": time_spec, "limit": 1000})
                payloads.append({
                    "metrics": [metric_name],
                    "group_by": [dimension],
                    "where": [{"dim": dimension, "op": "not_null"}],
                    "limit": 1000,
                })
            for payload in payloads:
                rows.append({"query_id": f"{domain}:{len([r for r in rows if r['query_id'].startswith(domain + ':')])}",
                             "parameters": payload})
    return rows


def main() -> None:
    rows = build()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")
    print(json.dumps({"path": str(OUT), "queries": len(rows),
                      "game": sum(r["query_id"].startswith("game:") for r in rows),
                      "video": sum(r["query_id"].startswith("video:") for r in rows)}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
