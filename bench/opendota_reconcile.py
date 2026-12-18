"""Reconcile local Dota hero aggregates with OpenDota's public heroStats snapshot.

The local population and the public API population are not equivalent. In
particular, pro/non-pro coverage and observation windows cannot be aligned by
this adapter, so a successful run is a diagnostic comparison, not proof that
the local lake is a complete copy of OpenDota.
"""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import duckdb

from bench.common import RunCard

HERO_STATS_URL = "https://api.opendota.com/api/heroStats"
TARGET_PP = 0.5
LIMITATIONS = [
    "Local matches are not filtered for pro status; OpenDota pro_* fields are excluded from the reference, "
    "so pro/non-pro populations are not directly comparable.",
    "OpenDota heroStats is a rolling public snapshot without a selectable time window; local min/max dt "
    "are recorded, but the two observation windows are not directly comparable.",
    "The reference aggregates only OpenDota bracket fields 1_* through 8_* (or an explicitly supplied "
    "non-pro pick/win snapshot); coverage, region, game mode, patch and match ingestion completeness may differ.",
    "The <0.5pp target is diagnostic and does not establish dataset equivalence or correctness.",
]


def _number(value: Any, field: str, hero_id: int) -> float:
    if isinstance(value, bool):
        raise ValueError(f"hero {hero_id}: {field} must be numeric, not boolean")
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"hero {hero_id}: invalid {field}={value!r}") from exc
    if not math.isfinite(result) or result < 0:
        raise ValueError(f"hero {hero_id}: {field} must be finite and non-negative")
    return result


def parse_hero_stats(payload: Any) -> tuple[dict[int, dict[str, Any]], dict[str, Any]]:
    """Parse a raw heroStats array or a JSON envelope, excluding pro counts."""
    if isinstance(payload, dict):
        for key in ("result", "heroes", "heroStats", "data"):
            if key in payload:
                payload = payload[key]
                break
    if not isinstance(payload, list) or not payload:
        raise ValueError("heroStats reference must be a non-empty JSON array")

    heroes: dict[int, dict[str, Any]] = {}
    source_modes: set[str] = set()
    for item in payload:
        if not isinstance(item, dict) or "id" not in item:
            raise ValueError("each heroStats entry must be an object with an integer id")
        raw_id = item["id"]
        if isinstance(raw_id, bool):
            raise ValueError("hero id must be an integer, not boolean")
        try:
            hero_id = int(raw_id)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"invalid hero id={raw_id!r}") from exc
        if hero_id <= 0 or hero_id != raw_id:
            raise ValueError(f"invalid hero id={raw_id!r}")
        if hero_id in heroes:
            raise ValueError(f"duplicate hero id={hero_id}")

        bracket_fields = [f"{tier}_{metric}" for tier in range(1, 9) for metric in ("pick", "win")]
        if any(field in item for field in bracket_fields):
            picks = sum(_number(item.get(f"{tier}_pick", 0), f"{tier}_pick", hero_id) for tier in range(1, 9))
            wins = sum(_number(item.get(f"{tier}_win", 0), f"{tier}_win", hero_id) for tier in range(1, 9))
            mode = "opendota_brackets_1_to_8_non_pro"
        elif "pick" in item or "win" in item:
            # Accept an explicitly saved non-pro aggregate, but never infer it
            # from pro_pick/pro_win or silently mix the two representations.
            if "pick" not in item or "win" not in item:
                raise ValueError(f"hero {hero_id}: generic pick/win must both be supplied")
            picks = _number(item["pick"], "pick", hero_id)
            wins = _number(item["win"], "win", hero_id)
            mode = "explicit_non_pro_pick_win_snapshot"
        else:
            raise ValueError(f"hero {hero_id}: no non-pro pick/win statistics found")
        if wins > picks:
            raise ValueError(f"hero {hero_id}: wins ({wins}) exceed picks ({picks})")
        heroes[hero_id] = {
            "hero_id": hero_id,
            "hero_name": item.get("localized_name") or item.get("name") or str(hero_id),
            "reference_picks": picks,
            "reference_wins": wins,
            "reference_win_rate": wins / picks if picks else None,
            "pro_picks_excluded": _number(item.get("pro_pick", 0), "pro_pick", hero_id),
            "pro_wins_excluded": _number(item.get("pro_win", 0), "pro_win", hero_id),
        }
        source_modes.add(mode)
    if len(source_modes) != 1:
        raise ValueError("reference mixes bracket and generic pick/win representations")
    total_picks = sum(hero["reference_picks"] for hero in heroes.values())
    if total_picks <= 0:
        raise ValueError("heroStats reference has no non-pro picks")
    for hero in heroes.values():
        hero["reference_pick_rate"] = hero["reference_picks"] / total_picks
    return heroes, {"field_source": next(iter(source_modes)), "heroes": len(heroes), "total_non_pro_picks": total_picks}


def load_reference(reference: Path | None, timeout: float = 30.0) -> tuple[dict[int, dict[str, Any]], dict[str, Any], Path | None]:
    """Load the official API or an explicit offline JSON snapshot."""
    if reference is not None:
        if not reference.is_file():
            raise FileNotFoundError(f"OpenDota reference JSON not found: {reference}")
        payload = json.loads(reference.read_text(encoding="utf-8-sig"))
        heroes, summary = parse_hero_stats(payload)
        return heroes, {"kind": "offline_reference", "url": HERO_STATS_URL, **summary}, reference

    request = Request(HERO_STATS_URL, headers={"Accept": "application/json", "User-Agent": "meta-lens-bench/1"})
    try:
        with urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (HTTPError, URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"OpenDota heroStats API failed; no reference result was produced: {exc}") from exc
    heroes, summary = parse_hero_stats(payload)
    return heroes, {"kind": "official_api", "url": HERO_STATS_URL, **summary}, None


def aggregate_local(db_path: Path) -> tuple[dict[int, dict[str, Any]], dict[str, Any]]:
    """Read player-match rows read-only and aggregate by hero_id."""
    if not db_path.is_file():
        raise FileNotFoundError(f"serving DuckDB not found: {db_path}")
    con = duckdb.connect(str(db_path), read_only=True)
    try:
        rows = con.execute(
            """
            SELECT hero_id,
                   COUNT(*) AS picks,
                   COUNT(*) FILTER (WHERE win) AS wins,
                   COUNT(DISTINCT match_id) AS matches,
                   MIN(dt) AS first_dt,
                   MAX(dt) AS last_dt
            FROM lake.dwd.dota_player_match
            WHERE hero_id IS NOT NULL
            GROUP BY hero_id
            ORDER BY hero_id
            """
        ).fetchall()
    finally:
        con.close()
    if not rows:
        raise ValueError("lake.dwd.dota_player_match contains no player-match rows")
    total_picks = sum(int(row[1]) for row in rows)
    heroes = {
        int(row[0]): {
            "hero_id": int(row[0]),
            "local_picks": int(row[1]),
            "local_wins": int(row[2]),
            "local_matches": int(row[3]),
            "local_win_rate": int(row[2]) / int(row[1]),
            "local_pick_rate": int(row[1]) / total_picks,
            "first_dt": row[4].isoformat() if row[4] else None,
            "last_dt": row[5].isoformat() if row[5] else None,
        }
        for row in rows
    }
    dates = [hero[key] for hero in heroes.values() for key in ("first_dt", "last_dt") if hero[key]]
    return heroes, {
        "heroes": len(heroes),
        "total_player_picks": total_picks,
        "total_matches": con_total_matches(db_path),
        "first_dt": min(dates) if dates else None,
        "last_dt": max(dates) if dates else None,
    }


def con_total_matches(db_path: Path) -> int:
    con = duckdb.connect(str(db_path), read_only=True)
    try:
        return int(con.execute("SELECT COUNT(DISTINCT match_id) FROM lake.dwd.dota_player_match").fetchone()[0])
    finally:
        con.close()


def reconcile(local: dict[int, dict[str, Any]], reference: dict[int, dict[str, Any]]) -> list[dict[str, Any]]:
    details = []
    for hero_id in sorted(set(local) | set(reference)):
        item = {"hero_id": hero_id, "hero_name": reference.get(hero_id, {}).get("hero_name") or str(hero_id),
                "status": "compared" if hero_id in local and hero_id in reference else "local_only" if hero_id in local else "reference_only",
                "local_win_rate": None, "local_pick_rate": None, "reference_win_rate": None, "reference_pick_rate": None,
                "win_rate_diff_pp": None, "pick_rate_diff_pp": None, "within_0_5pp": None}
        if hero_id in local:
            item.update({key: local[hero_id][key] for key in ("local_picks", "local_wins", "local_matches", "local_win_rate",
                                                              "local_pick_rate", "first_dt", "last_dt")})
        if hero_id in reference:
            item.update({key: reference[hero_id][key] for key in ("reference_picks", "reference_wins", "reference_win_rate",
                                                                  "reference_pick_rate")})
        if hero_id in local and hero_id in reference and item["reference_win_rate"] is None:
            item["status"] = "reference_no_non_pro_picks"
        if item["status"] == "compared":
            item["win_rate_diff_pp"] = (item["local_win_rate"] - item["reference_win_rate"]) * 100
            item["pick_rate_diff_pp"] = (item["local_pick_rate"] - item["reference_pick_rate"]) * 100
            item["within_0_5pp"] = abs(item["win_rate_diff_pp"]) < TARGET_PP and abs(item["pick_rate_diff_pp"]) < TARGET_PP
        details.append(item)
    return details


def run(db_path: Path, reference: Path | None = None, out_dir: Path | None = None, timeout: float = 30.0) -> dict[str, Any]:
    card = RunCard("opendota_reconcile", "T2", out_dir)
    try:
        for limitation in LIMITATIONS:
            card.note(limitation)
        card.dataset("serving", db_path)
        local, local_summary = aggregate_local(db_path)
        reference_heroes, reference_summary, saved_reference = load_reference(reference, timeout)
        if saved_reference:
            card.dataset("opendota_hero_stats", saved_reference)
        card.metric("local_scope", local_summary)
        card.metric("reference_scope", reference_summary)
        details = reconcile(local, reference_heroes)
        compared = [item for item in details if item["status"] == "compared"]
        exceeded = [item for item in compared if not item["within_0_5pp"]]
        max_win = max((abs(item["win_rate_diff_pp"]) for item in compared), default=None)
        max_pick = max((abs(item["pick_rate_diff_pp"]) for item in compared), default=None)
        target_met = bool(compared) and not exceeded
        card.metric("compared_heroes", len(compared))
        card.metric("local_only_heroes", sum(item["status"] == "local_only" for item in details))
        card.metric("reference_only_heroes", sum(item["status"] == "reference_only" for item in details))
        card.metric("items_over_0_5pp", len(exceeded))
        card.metric("max_abs_win_rate_diff_pp", max_win)
        card.metric("max_abs_pick_rate_diff_pp", max_pick)
        card.metric("target_pp", TARGET_PP, comparison="strictly less than")
        card.metric("target_met", target_met)
        artifact = card.out_dir / "heroes.json"
        artifact.write_text(json.dumps(details, ensure_ascii=False, indent=2), encoding="utf-8")
        card.artifact(artifact)
        return card.finish()
    except Exception as exc:
        card.note("Run failed; missing or invalid API reference data is never replaced with synthetic results.")
        card.finish("failed", f"{type(exc).__name__}: {exc}")
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path(os.environ.get("ML_DB_PATH", "data/serving/serving.duckdb")))
    parser.add_argument("--reference", type=Path, help="offline official heroStats JSON; omit to call the official API")
    parser.add_argument("--out", type=Path, help="RunCard and hero detail output directory")
    parser.add_argument("--timeout", type=float, default=30.0, help="OpenDota API timeout in seconds")
    args = parser.parse_args(argv)
    try:
        result = run(args.db, args.reference, args.out, args.timeout)
    except Exception as exc:
        parser.exit(1, f"OpenDota reconciliation failed: {exc}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
