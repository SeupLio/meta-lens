"""查询执行与账本：所有取数都留痕（query_id → SQL → 结果），供 Agent 引用与校验器复核。"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import pathlib
import sqlite3
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Protocol

from common import paths


@dataclass
class QueryResult:
    query_id: str
    sql: str
    rows: list[dict[str, Any]]
    elapsed_ms: float
    dialect: str = "duckdb"
    engine: str = ""
    created_at: str = field(default_factory=lambda: dt.datetime.now(dt.timezone.utc).isoformat())

    def to_dict(self) -> dict[str, Any]:
        return {"query_id": self.query_id, "sql": self.sql, "rows": self.rows,
                "elapsed_ms": self.elapsed_ms, "dialect": self.dialect, "engine": self.engine,
                "created_at": self.created_at}


class Executor(Protocol):
    def execute(self, sql: str, limit: int | None = None) -> list[dict[str, Any]]: ...


class DuckDBExecutor:
    def __init__(self, path: str | pathlib.Path = ":memory:", read_only: bool = False) -> None:
        import duckdb

        self.path = str(path)
        self.con = duckdb.connect(self.path, read_only=read_only) if self.path != ":memory:" else duckdb.connect()
        self.con.execute("INSTALL iceberg; LOAD iceberg;") if False else None

    def execute(self, sql: str, limit: int | None = None) -> list[dict[str, Any]]:
        cur = self.con.execute(sql)
        cols = [d[0] for d in cur.description]
        rows = cur.fetchall()
        out = [dict(zip(cols, r, strict=False)) for r in rows]
        return out[:limit] if limit else out

    def close(self) -> None:
        self.con.close()


class SparkExecutor:
    """通过 pyspark 执行（湖表查询）。慢，用于全量/对账，不用于交互。"""

    def __init__(self, session=None) -> None:
        from common.spark import get_spark

        self.spark = session or get_spark("ml-executor")

    def execute(self, sql: str, limit: int | None = None) -> list[dict[str, Any]]:
        df = self.spark.sql(sql)
        rows = [r.asDict() for r in df.limit(limit).collect()] if limit else [r.asDict() for r in df.collect()]
        for r in rows:
            for k, v in list(r.items()):
                if isinstance(v, (dt.date, dt.datetime)):
                    r[k] = v.isoformat()
        return rows


class Ledger:
    """SQLite 账本：会话内查询可回放，跨会话可审计。"""

    def __init__(self, path: str | pathlib.Path | None = None) -> None:
        self.path = pathlib.Path(path or paths.DB / "ledger.sqlite")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._init()

    def _init(self) -> None:
        with sqlite3.connect(self.path) as con:
            con.execute("""CREATE TABLE IF NOT EXISTS queries(
                query_id TEXT PRIMARY KEY, sql TEXT, dialect TEXT, engine TEXT, domain TEXT,
                metrics TEXT, dims TEXT, rows_json TEXT, row_count INTEGER, elapsed_ms REAL, created_at TEXT)""")

    def record(self, sql: str, rows: list[dict[str, Any]], *, dialect: str = "duckdb", engine: str = "",
               domain: str = "", metrics: list[str] | None = None, dims: list[str] | None = None,
               elapsed_ms: float = 0.0, query_id: str | None = None) -> QueryResult:
        qid = query_id or hashlib.sha1(f"{sql}|{time.time_ns()}".encode()).hexdigest()[:10]
        res = QueryResult(qid, sql, rows, elapsed_ms, dialect, engine)
        with sqlite3.connect(self.path) as con:
            con.execute("INSERT OR REPLACE INTO queries VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                        (qid, sql, dialect, engine, domain, json.dumps(metrics or [], ensure_ascii=False),
                         json.dumps(dims or [], ensure_ascii=False),
                         json.dumps(rows[:2000], ensure_ascii=False, default=str), len(rows), elapsed_ms,
                         res.created_at))
        return res

    def get(self, query_id: str) -> QueryResult | None:
        with sqlite3.connect(self.path) as con:
            row = con.execute("SELECT * FROM queries WHERE query_id=?", (query_id,)).fetchone()
        if not row:
            return None
        return QueryResult(row[0], row[1], json.loads(row[7]), row[9], row[2], row[3], row[10])

    def results_map(self, query_ids: list[str]) -> dict[str, list[dict[str, Any]]]:
        out = {}
        for qid in query_ids:
            r = self.get(qid)
            if r:
                out[qid] = r.rows
        return out

    def count(self) -> int:
        with sqlite3.connect(self.path) as con:
            return con.execute("SELECT COUNT(*) FROM queries").fetchone()[0]


class SemanticSession:
    """语义层门面：compile → execute → ledger，Agent 只依赖这一个入口。"""

    def __init__(self, graph, executor: Executor, ledger: Ledger, dialect: str = "duckdb") -> None:
        from .compiler import MetricCompiler

        self.graph = graph
        self.compiler = MetricCompiler(graph)
        self.executor = executor
        self.ledger = ledger
        self.dialect = dialect

    def query(self, q, limit: int | None = None) -> QueryResult:
        plan = self.compiler.compile_plan(q, dialect=self.dialect)
        t0 = time.perf_counter()
        rows = self.executor.execute(plan.sql, limit=limit)
        elapsed = (time.perf_counter() - t0) * 1000
        return self.ledger.record(plan.sql, rows, dialect=self.dialect, engine=type(self.executor).__name__,
                                  domain=self.graph.domain, metrics=q.metrics,
                                  dims=list(q.group_by), elapsed_ms=elapsed)

    def query_json(self, payload: dict | str, limit: int | None = None) -> QueryResult:
        from .schema import MetricQuery

        if isinstance(payload, str):
            payload = json.loads(payload)
        return self.query(MetricQuery.model_validate(payload), limit=limit)

    def explain(self, q) -> dict[str, Any]:
        return self.compiler.compile_plan(q, dialect=self.dialect).to_dict()


def new_query_id(prefix: str = "q") -> str:
    return f"{prefix}{uuid.uuid4().hex[:8]}"
