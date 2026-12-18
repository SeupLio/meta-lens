"""OpenDota 采集器：玩家对局（高吞吐）+ 公开对局（规模）+ 对局详情（深度）。

一致性保证：
- **断点续传**：每个玩家一个游标（less_than_match_id），每页写完才推进游标；
- **去重**：写出前按 (match_id, account_id) 去重（跨玩家重复的对局很常见）；
- **可审计**：每页写 fetch_log，采集结束后可对账 pages/rows/duplicate_pages。

输出：data/raw/opendota/<dataset>/dt=<采集日>/part-<n>.jsonl（一行一条规范化记录 + 原始字段）。
"""
from __future__ import annotations

import datetime as dt
import json
import pathlib
import time
from dataclasses import dataclass
from typing import Any, Iterable

from common import paths

from .client import OpenDotaClient
from .cursors import CursorStore

# 国家 → 大区（业务口径，用于 region 维度；未知归 OTHER）
REGION_MAP = {
    "CN": "CN", "HK": "CN", "MO": "CN", "TW": "CN",
    "SEA": "SEA",
}
SEA_COUNTRIES = {"SG", "MY", "TH", "VN", "PH", "ID", "IN", "PK", "BD", "LK", "NP", "KH", "LA", "MM", "BN", "TL"}
CIS_COUNTRIES = {"RU", "UA", "BY", "KZ", "UZ", "AM", "AZ", "GE", "KG", "TJ", "TM", "MD"}
EU_COUNTRIES = {"DE", "FR", "GB", "SE", "FI", "NO", "DK", "NL", "BE", "PL", "CZ", "SK", "AT", "CH", "ES",
                "PT", "IT", "GR", "RO", "BG", "HU", "HR", "RS", "SI", "LT", "LV", "EE", "IE", "IS", "LU"}
NA_COUNTRIES = {"US", "CA", "MX"}
SA_COUNTRIES = {"BR", "AR", "CL", "PE", "CO", "VE", "EC", "BO", "PY", "UY"}


def country_to_region(cc: str | None) -> str:
    if not cc:
        return "OTHER"
    cc = cc.upper()
    if cc in REGION_MAP:
        return REGION_MAP[cc]
    if cc in SEA_COUNTRIES:
        return "SEA"
    if cc in CIS_COUNTRIES:
        return "CIS"
    if cc in EU_COUNTRIES:
        return "EU"
    if cc in NA_COUNTRIES:
        return "NA"
    if cc in SA_COUNTRIES:
        return "SA"
    return "OTHER"


@dataclass
class CollectorConfig:
    rate_per_min: float = 55.0
    page_size: int = 100
    max_pages_per_player: int = 30
    out_root: pathlib.Path = paths.RAW / "opendota"
    db_path: pathlib.Path = paths.DB / "cursors.sqlite"


class _ShardWriter:
    """按采集日期分片写 JSONL，写完即 flush，进程被 kill 也不丢已写数据。"""

    def __init__(self, root: pathlib.Path, dataset: str) -> None:
        self.dir = root / dataset / f"dt={dt.date.today().isoformat()}"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.n = len(list(self.dir.glob("part-*.jsonl")))
        self.fh = (self.dir / f"part-{self.n:04d}.jsonl").open("a", encoding="utf-8")
        self.count = 0

    def write(self, rec: dict[str, Any]) -> None:
        self.fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        self.count += 1
        if self.count % 500 == 0:
            self.fh.flush()

    def close(self) -> None:
        self.fh.flush()
        self.fh.close()


class PlayerMatchCollector:
    """按玩家抓取对局列表（100 行/请求，含 KDA/GPM/胜负/段位）。"""

    SOURCE = "opendota.player_matches"

    def __init__(self, client: OpenDotaClient, store: CursorStore, cfg: CollectorConfig | None = None) -> None:
        self.client = client
        self.store = store
        self.cfg = cfg or CollectorConfig()
        self._seen: set[tuple[int, int]] = set()
        self._writer: _ShardWriter | None = None

    def _w(self) -> _ShardWriter:
        if self._writer is None:
            self._writer = _ShardWriter(self.cfg.out_root, "player_matches")
        return self._writer

    def normalize(self, row: dict[str, Any], account_id: int, region: str) -> dict[str, Any]:
        radiant_win = bool(row.get("radiant_win"))
        slot = int(row.get("player_slot", 0))
        is_radiant = slot < 128
        return {
            "match_id": row.get("match_id"),
            "account_id": account_id,
            "player_slot": slot,
            "is_radiant": is_radiant,
            "win": bool(radiant_win) if is_radiant else (not radiant_win),
            "hero_id": row.get("hero_id"),
            "kills": row.get("kills", 0) or 0,
            "deaths": row.get("deaths", 0) or 0,
            "assists": row.get("assists", 0) or 0,
            "duration_s": row.get("duration", 0) or 0,
            "game_mode": row.get("game_mode"),
            "lobby_type": row.get("lobby_type"),
            "start_time": row.get("start_time"),
            "rank_tier": row.get("average_rank") or 0,
            "region": region,
            "party_size": row.get("party_size"),
            "leaver_status": row.get("leaver_status"),
            "source_account": account_id,
            "_ingested_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        }

    def run(self, players: Iterable[tuple[int, str]], target_rows: int, progress_every: int = 20) -> dict[str, Any]:
        t0 = time.time()
        total_new = 0
        players = list(players)
        for i, (acc, cc) in enumerate(players, 1):
            if total_new >= target_rows:
                break
            region = country_to_region(cc)
            cursor = self.store.get(self.SOURCE, str(acc))
            page = int(cursor.get("page", 0)) if cursor else 0
            last_mid = int(cursor.get("last_match_id", 0)) if cursor else None
            for p in range(page, self.cfg.max_pages_per_player):
                rows = self.client.player_matches(acc, limit=self.cfg.page_size, less_than_match_id=last_mid)
                if not rows:
                    self.store.set(self.SOURCE, str(acc), {"page": 0, "last_match_id": None, "done": True})
                    break
                new = 0
                for row in rows:
                    key = (int(row.get("match_id", 0)), acc)
                    if key in self._seen:
                        continue
                    self._seen.add(key)
                    self._w().write(self.normalize(row, acc, region))
                    new += 1
                total_new += new
                last_mid = min(int(r["match_id"]) for r in rows)
                self.store.set(self.SOURCE, str(acc), {"page": p + 1, "last_match_id": last_mid})
                self.store.log(self.SOURCE, str(acc), p, new)
                if len(rows) < self.cfg.page_size or total_new >= target_rows:
                    break
            if i % progress_every == 0:
                print(f"[collect] players={i}/{len(players)} rows={total_new} "
                      f"elapsed={time.time()-t0:.0f}s stats={self.client.stats.as_dict()}", flush=True)
        if self._writer:
            self._writer.close()
        summary = {
            "dataset": "player_matches",
            "rows_written": total_new,
            "players_visited": len(players),
            "elapsed_s": round(time.time() - t0, 1),
            "client": self.client.stats.as_dict(),
            "log": self.store.log_summary(self.SOURCE),
        }
        (self.cfg.out_root / "player_matches").mkdir(parents=True, exist_ok=True)
        (self.cfg.out_root / "player_matches" / "_last_run.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        return summary


class PublicMatchCollector:
    """公开对局（100 场/请求）：只含对局级字段 + 双方英雄，用于规模与英雄组合分析。"""

    SOURCE = "opendota.public_matches"

    def __init__(self, client: OpenDotaClient, store: CursorStore, cfg: CollectorConfig | None = None) -> None:
        self.client = client
        self.store = store
        self.cfg = cfg or CollectorConfig()
        self._writer: _ShardWriter | None = None
        self._seen: set[int] = set()

    def _w(self) -> _ShardWriter:
        if self._writer is None:
            self._writer = _ShardWriter(self.cfg.out_root, "public_matches")
        return self._writer

    def run(self, target_matches: int, max_pages: int = 500) -> dict[str, Any]:
        t0 = time.time()
        cur = self.store.get(self.SOURCE, "global") or {}
        last = cur.get("last_match_id")
        written = 0
        pages = 0
        while written < target_matches and pages < max_pages:
            rows = self.client.public_matches(less_than_match_id=last)
            if not rows:
                break
            for row in rows:
                mid = int(row.get("match_id", 0))
                if mid in self._seen:
                    continue
                self._seen.add(mid)
                rec = dict(row)
                rec["_ingested_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
                self._w().write(rec)
                written += 1
            last = min(int(r["match_id"]) for r in rows)
            pages += 1
            self.store.set(self.SOURCE, "global", {"last_match_id": last, "pages": pages})
            self.store.log(self.SOURCE, "global", pages, len(rows))
            if pages % 20 == 0:
                print(f"[public] pages={pages} matches={written} stats={self.client.stats.as_dict()}", flush=True)
        if self._writer:
            self._writer.close()
        summary = {"dataset": "public_matches", "matches_written": written, "pages": pages,
                   "elapsed_s": round(time.time() - t0, 1), "client": self.client.stats.as_dict(),
                   "log": self.store.log_summary(self.SOURCE)}
        (self.cfg.out_root / "public_matches").mkdir(parents=True, exist_ok=True)
        (self.cfg.out_root / "public_matches" / "_last_run.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        return summary


class MatchDetailCollector:
    """对局详情（1 请求/场）：完整 10 人数据 + 天辉/夜魇、时长、模式；用于 ODS 原始层与质量校验。"""

    SOURCE = "opendota.match_detail"

    def __init__(self, client: OpenDotaClient, store: CursorStore, cfg: CollectorConfig | None = None) -> None:
        self.client = client
        self.store = store
        self.cfg = cfg or CollectorConfig()
        self._writer: _ShardWriter | None = None

    def _w(self) -> _ShardWriter:
        if self._writer is None:
            self._writer = _ShardWriter(self.cfg.out_root, "match_detail")
        return self._writer

    def run(self, match_ids: Iterable[int], target: int = 1000) -> dict[str, Any]:
        t0 = time.time()
        done = self.store.get(self.SOURCE, "done") or []
        done_set = set(done)
        n = 0
        for mid in match_ids:
            if n >= target:
                break
            if mid in done_set:
                continue
            try:
                detail = self.client.match(int(mid))
            except RuntimeError:
                self.store.log(self.SOURCE, str(mid), 0, 0, status="error")
                continue
            if not detail or "players" not in detail:
                continue
            self._w().write({"match_id": mid, "payload": detail})
            done_set.add(mid)
            n += 1
            if n % 200 == 0:
                self.store.set(self.SOURCE, "done", sorted(done_set))
                print(f"[detail] {n} matches stats={self.client.stats.as_dict()}", flush=True)
        self.store.set(self.SOURCE, "done", sorted(done_set))
        if self._writer:
            self._writer.close()
        summary = {"dataset": "match_detail", "matches": n, "elapsed_s": round(time.time() - t0, 1),
                   "client": self.client.stats.as_dict()}
        (self.cfg.out_root / "match_detail").mkdir(parents=True, exist_ok=True)
        (self.cfg.out_root / "match_detail" / "_last_run.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        return summary
