"""游标（断点续传）存储：SQLite。

生产环境通常用 Postgres；本机无 root、无法起 PG 服务，故用 SQLite（WAL）替代，
接口按 key-value + 版本号设计，换成 PG 只需替换 Store 实现（见 docs/decisions/0002-no-docker.md）。
"""
from __future__ import annotations

import json
import pathlib
import sqlite3
import time
from typing import Any

from common import paths


class CursorStore:
    def __init__(self, path: str | pathlib.Path | None = None) -> None:
        self.path = pathlib.Path(path or paths.DB / "cursors.sqlite")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._con() as con:
            con.execute("""CREATE TABLE IF NOT EXISTS cursors(
                source TEXT, key TEXT, value TEXT, updated_at REAL, PRIMARY KEY(source, key))""")
            con.execute("""CREATE TABLE IF NOT EXISTS fetch_log(
                source TEXT, key TEXT, page INTEGER, rows INTEGER, ts REAL, status TEXT)""")

    def _con(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.path, timeout=30)
        con.execute("PRAGMA journal_mode=WAL")
        return con

    def get(self, source: str, key: str, default: Any = None) -> Any:
        with self._con() as con:
            row = con.execute("SELECT value FROM cursors WHERE source=? AND key=?", (source, key)).fetchone()
        return json.loads(row[0]) if row else default

    def set(self, source: str, key: str, value: Any) -> None:
        with self._con() as con:
            con.execute("INSERT OR REPLACE INTO cursors VALUES (?,?,?,?)",
                        (source, key, json.dumps(value), time.time()))

    def log(self, source: str, key: str, page: int, rows: int, status: str = "ok") -> None:
        with self._con() as con:
            con.execute("INSERT INTO fetch_log VALUES (?,?,?,?,?,?)", (source, key, page, rows, time.time(), status))

    def log_summary(self, source: str) -> dict[str, Any]:
        with self._con() as con:
            row = con.execute("SELECT COUNT(*), COALESCE(SUM(rows),0) FROM fetch_log WHERE source=?",
                              (source,)).fetchone()
            dup = con.execute("SELECT COUNT(*) FROM (SELECT key,page,COUNT(*) c FROM fetch_log "
                              "WHERE source=? GROUP BY key,page HAVING c>1)", (source,)).fetchone()[0]
        return {"pages": row[0], "rows": row[1], "duplicate_pages": dup}

    def all(self, source: str) -> dict[str, Any]:
        with self._con() as con:
            rows = con.execute("SELECT key,value FROM cursors WHERE source=?", (source,)).fetchall()
        return {k: json.loads(v) for k, v in rows}
