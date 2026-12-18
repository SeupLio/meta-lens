"""采集 CLI。

用法：
  python -m ingest.opendota.cli heroes
  python -m ingest.opendota.cli explorer --dataset player_matches --pages 40
  python -m ingest.opendota.cli players --target-rows 200000      # 玩家维度（断点续传演示）
"""
from __future__ import annotations

import argparse
import json
import sys

from common import paths

from .client import OpenDotaClient
from .collector import CollectorConfig, MatchDetailCollector, PlayerMatchCollector, PublicMatchCollector
from .cursors import CursorStore
from .explorer import ExplorerCollector


def main() -> int:
    ap = argparse.ArgumentParser(prog="ingest.opendota")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("heroes", help="抓英雄维表")

    ex = sub.add_parser("explorer", help="Explorer SQL 大批量拉取")
    ex.add_argument("--dataset", default="player_matches", choices=["player_matches", "matches_meta"])
    ex.add_argument("--pages", type=int, default=40)
    ex.add_argument("--rate", type=float, default=20.0, help="请求间隔秒")

    pl = sub.add_parser("players", help="按玩家抓取（断点续传/限速演示）")
    pl.add_argument("--target-rows", type=int, default=200_000)
    pl.add_argument("--rate", type=float, default=55.0)
    pl.add_argument("--max-pages", type=int, default=30)

    pm = sub.add_parser("public", help="公开对局（对局级）")
    pm.add_argument("--target-matches", type=int, default=20000)

    md = sub.add_parser("detail", help="对局详情（ODS 原始层）")
    md.add_argument("--target", type=int, default=500)
    md.add_argument("--from-public", action="store_true")

    a = ap.parse_args()
    store = CursorStore(paths.DB / "cursors.sqlite")

    if a.cmd == "heroes":
        c = ExplorerCollector(store, rate_limit_s=2)
        print(json.dumps(c.pull_hero_stats(), ensure_ascii=False))
        c.close()
        return 0

    if a.cmd == "explorer":
        c = ExplorerCollector(store, rate_limit_s=a.rate)
        if a.dataset == "player_matches":
            out = c.pull_player_matches(max_pages=a.pages)
        else:
            out = c.pull_matches_meta(max_pages=a.pages)
        print(json.dumps(out, ensure_ascii=False, indent=2))
        c.close()
        return 0

    client = OpenDotaClient(rate_per_min=a.rate if hasattr(a, "rate") else 55)
    try:
        if a.cmd == "players":
            players = client.pro_players()
            seeds = [(int(p["account_id"]), p.get("country_code") or "") for p in players if p.get("account_id")]
            cfg = CollectorConfig(rate_per_min=a.rate, max_pages_per_player=a.max_pages)
            col = PlayerMatchCollector(client, store, cfg)
            out = col.run(seeds, target_rows=a.target_rows)
        elif a.cmd == "public":
            col = PublicMatchCollector(client, store)
            out = col.run(target_matches=a.target_matches)
        else:
            ids = []
            if a.from_public:
                import glob

                for f in sorted(glob.glob(str(paths.RAW / "opendota" / "public_matches" / "dt=*" / "*.jsonl"))):
                    with open(f, encoding="utf-8") as fh:
                        for line in fh:
                            ids.append(json.loads(line)["match_id"])
            col = MatchDetailCollector(client, store)
            out = col.run(ids, target=a.target)
        print(json.dumps(out, ensure_ascii=False, indent=2))
    finally:
        client.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
