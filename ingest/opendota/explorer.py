"""OpenDota Explorer（只读 SQL 接口）采集器：一次请求最多 10 万行，是游戏域的规模来源。

为什么用它：`/players/{id}/matches` 每次只能拿 100 行、且有每日额度；Explorer 允许对
`player_matches` / `matches` 做 keyset 分页查询，10 万行/请求（实测 3 秒 / 33MB）。
本模块遵守：只读 SELECT、单请求限速（默认 20s 一次）、按 match_id 倒序 keyset 分页、游标可续传。

产出（JSONL，落 data/raw/opendota/explorer/<dataset>/dt=<采集日>/）：
  player_matches : 玩家×对局明细（含 KDA/GPM/补刀/伤害/等级/胜负/模式/版本/机房）
  matches_meta   : 对局级元数据（时长、天辉胜、机房、版本、一血时间）
"""
from __future__ import annotations

import datetime as dt
import json
import pathlib
import time
from typing import Any

import httpx

from common import paths

from .cursors import CursorStore

EXPLORER = "https://api.opendota.com/api/explorer"

PLAYER_MATCH_SQL = """
SELECT pm.match_id, pm.account_id, pm.player_slot, pm.hero_id,
       pm.kills, pm.deaths, pm.assists, pm.gold_per_min, pm.xp_per_min,
       pm.last_hits, pm.denies, pm.hero_damage, pm.tower_damage, pm.hero_healing,
       pm.level, pm.net_worth, pm.lane, pm.lane_role, pm.is_roaming, pm.party_size,
       pm.firstblood_claimed, pm.stuns, pm.leaver_status,
       m.start_time, m.duration, m.game_mode, m.lobby_type, m.radiant_win,
       m.cluster, m.version, m.first_blood_time, m.radiant_score, m.dire_score
FROM player_matches pm JOIN matches m USING (match_id)
WHERE pm.match_id < {cursor}
ORDER BY pm.match_id DESC
LIMIT {limit}
"""

MATCH_META_SQL = """
SELECT match_id, start_time, duration, game_mode, lobby_type, radiant_win,
       cluster, version, first_blood_time, radiant_score, dire_score, human_players
FROM matches
WHERE match_id < {cursor}
ORDER BY match_id DESC
LIMIT {limit}
"""


class ExplorerCollector:
    SOURCE = "opendota.explorer"

    def __init__(self, store: CursorStore, rate_limit_s: float = 20.0, page_size: int = 100_000,
                 out_root: pathlib.Path | None = None, timeout: float = 300.0) -> None:
        self.store = store
        self.rate_limit_s = rate_limit_s
        self.page_size = page_size
        self.out_root = out_root or (paths.RAW / "opendota" / "explorer")
        self._client = httpx.Client(timeout=timeout, headers={"User-Agent": "meta-lens/0.1 (research)"})
        self._last_call = 0.0
        self.stats = {"requests": 0, "rows": 0, "bytes": 0, "errors": 0, "throttled": 0}

    # ------------------------------------------------------------------ HTTP
    def _query(self, sql: str, retries: int = 6) -> list[dict[str, Any]]:
        for attempt in range(retries):
            wait = self.rate_limit_s - (time.monotonic() - self._last_call)
            if wait > 0:
                time.sleep(wait)
            t0 = time.monotonic()
            try:
                r = self._client.get(EXPLORER, params={"sql": sql})
                self._last_call = time.monotonic()
                self.stats["requests"] += 1
                if r.status_code == 429:
                    self.stats["throttled"] += 1
                    time.sleep(min(120, 10 * 2 ** attempt))
                    continue
                if r.status_code >= 500:
                    self.stats["errors"] += 1
                    time.sleep(min(120, 5 * 2 ** attempt))
                    continue
                r.raise_for_status()
                payload = r.json()
                self.stats["bytes"] += len(r.content)
                rows = payload.get("rows", [])
                self.stats["rows"] += len(rows)
                if attempt == 0 and time.monotonic() - t0 > 60:
                    print(f"[explorer] slow query {time.monotonic()-t0:.0f}s rows={len(rows)}", flush=True)
                return rows
            except (httpx.HTTPError, json.JSONDecodeError) as e:  # noqa: PERF203
                self.stats["errors"] += 1
                print(f"[explorer] error {e!r} attempt={attempt}", flush=True)
                time.sleep(min(60, 3 * 2 ** attempt))
        raise RuntimeError("Explorer 查询失败（重试耗尽）")

    # ------------------------------------------------------------------ 写入
    def _writer(self, dataset: str):
        d = self.out_root / dataset / f"dt={dt.date.today().isoformat()}"
        d.mkdir(parents=True, exist_ok=True)
        n = len(list(d.glob("part-*.jsonl")))
        return (d / f"part-{n:04d}.jsonl").open("w", encoding="utf-8"), d

    # ------------------------------------------------------------- player_matches
    def pull_player_matches(self, max_pages: int = 40, start_cursor: int | None = None) -> dict[str, Any]:
        cur = self.store.get(self.SOURCE, "player_matches") or {}
        cursor = start_cursor or int(cur.get("cursor", 10 ** 12))
        t0 = time.time()
        total = 0
        pages = 0
        fh, d = self._writer("player_matches")
        for p in range(max_pages):
            rows = self._query(PLAYER_MATCH_SQL.format(cursor=cursor, limit=self.page_size))
            if not rows:
                break
            for row in rows:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            total += len(rows)
            pages += 1
            cursor = min(int(r["match_id"]) for r in rows)
            self.store.set(self.SOURCE, "player_matches", {"cursor": cursor, "pages": pages, "rows": total})
            self.store.log(self.SOURCE, f"player_matches:{cursor}", p, len(rows))
            fh.flush()
            print(f"[explorer] page={pages} rows={total} cursor={cursor} "
                  f"elapsed={time.time()-t0:.0f}s", flush=True)
            if len(rows) < self.page_size:
                break
        fh.close()
        summary = {"dataset": "player_matches", "rows": total, "pages": pages, "cursor": cursor,
                   "elapsed_s": round(time.time() - t0, 1), "stats": self.stats, "dir": str(d)}
        (self.out_root / "player_matches" / "_last_run.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        return summary

    # ------------------------------------------------------------- matches_meta
    def pull_matches_meta(self, max_pages: int = 6) -> dict[str, Any]:
        cur = self.store.get(self.SOURCE, "matches_meta") or {}
        cursor = int(cur.get("cursor", 10 ** 12))
        total, pages = 0, 0
        fh, d = self._writer("matches_meta")
        for p in range(max_pages):
            rows = self._query(MATCH_META_SQL.format(cursor=cursor, limit=self.page_size))
            if not rows:
                break
            for row in rows:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            total += len(rows)
            pages += 1
            cursor = min(int(r["match_id"]) for r in rows)
            self.store.set(self.SOURCE, "matches_meta", {"cursor": cursor, "pages": pages, "rows": total})
            fh.flush()
            print(f"[explorer] meta page={pages} rows={total}", flush=True)
            if len(rows) < self.page_size:
                break
        fh.close()
        summary = {"dataset": "matches_meta", "rows": total, "pages": pages, "cursor": cursor,
                   "stats": self.stats, "dir": str(d)}
        (self.out_root / "matches_meta" / "_last_run.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        return summary

    # ------------------------------------------------------------------- heroes
    def pull_hero_stats(self) -> dict[str, Any]:
        wait = self.rate_limit_s - (time.monotonic() - self._last_call)
        if wait > 0:
            time.sleep(wait)
        r = self._client.get("https://api.opendota.com/api/heroStats")
        self._last_call = time.monotonic()
        r.raise_for_status()
        data = r.json()
        out = paths.RAW / "opendota" / "hero_stats.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        return {"heroes": len(data), "path": str(out)}

    def close(self) -> None:
        self._client.close()
