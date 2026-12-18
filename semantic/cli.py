"""`ml` 命令行：查指标、看编译出的 SQL、跑一致性检查、生成指标卡。

示例：
  ml metrics --domain game
  ml query '{"metrics":["win_rate"],"group_by":["hero__hero_name"],"order_by":[{"metric":"win_rate","desc":true}],"limit":5}' --domain game --show-sql
  ml explain '{"metrics":["picks","match_count"],"group_by":["player_match__dt"]}'
  ml check --domain video
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from rich.console import Console  # noqa: E402
from rich.table import Table  # noqa: E402

from semantic.executor import DuckDBExecutor, Ledger, SemanticSession, SparkExecutor  # noqa: E402
from semantic.loader import available_domains, load_domain  # noqa: E402
from semantic.schema import MetricQuery  # noqa: E402

console = Console()


def _session(domain: str, engine: str) -> SemanticSession:
    g = load_domain(domain)
    ledger = Ledger()
    if engine == "fixture":
        from semantic.tests.fixtures.dataset import build as build_fixture

        ex = DuckDBExecutor()
        build_fixture(ex.con)
        return SemanticSession(g, ex, ledger, dialect="duckdb")
    if engine == "serving":
        from serve.duckdb.build import connect

        return SemanticSession(g, DuckDBExecutor.__new__(DuckDBExecutor), ledger, dialect="duckdb") \
            if False else SemanticSession(g, _ServingExecutor(), ledger, dialect="duckdb")
    if engine == "spark":
        return SemanticSession(g, SparkExecutor(), ledger, dialect="spark")
    raise SystemExit(f"未知引擎 {engine}")


class _ServingExecutor:
    """DuckDB 服务层执行器（读 data/serving/serving.duckdb 的视图）。"""

    def __init__(self) -> None:
        from serve.duckdb.build import connect

        self.con = connect()
        self.con.execute("PRAGMA threads=16")

    def execute(self, sql: str, limit: int | None = None):
        cur = self.con.execute(sql)
        cols = [d[0] for d in cur.description]
        rows = [dict(zip(cols, r, strict=False)) for r in cur.fetchall()]
        return rows[:limit] if limit else rows


def cmd_metrics(a) -> int:
    g = load_domain(a.domain)
    t = Table(title=f"{a.domain} 指标（{len(g.metrics)} 个）")
    for c in ("name", "type", "owner", "format", "description"):
        t.add_column(c)
    for name, m in g.metrics.items():
        t.add_row(name, m.type, m.owner, m.format, (m.description or "")[:60])
    console.print(t)
    if a.json:
        print(json.dumps({n: m.model_dump() for n, m in g.metrics.items()}, ensure_ascii=False, indent=2))
    return 0


def cmd_card(a) -> int:
    from metric_platform.cards import build_card

    g = load_domain(a.domain)
    card = build_card(g, a.metric)
    print(json.dumps(card, ensure_ascii=False, indent=2))
    return 0


def cmd_query(a) -> int:
    g = load_domain(a.domain)
    q = MetricQuery.model_validate(json.loads(a.query))
    plan = _session(a.domain, a.engine)
    if a.show_sql or a.dry_run:
        p = plan.explain(q)
        console.print("[bold]SQL[/bold]")
        console.print(p["sql"], markup=False)
        for sq in p["subqueries"]:
            console.print(f"[dim]模型 {sq['model']}: joins={sq['joins']} pushed_filters={sq['pushed_filters']}[/dim]")
        for n in p["notes"]:
            console.print(f"[yellow]{n}[/yellow]")
        if a.dry_run:
            return 0
    res = plan.query(q, limit=a.limit or 50)
    console.print(f"[green]query_id={res.query_id}[/green] rows={len(res.rows)} {res.elapsed_ms:.0f}ms")
    if res.rows:
        t = Table()
        for k in res.rows[0]:
            t.add_column(str(k))
        for r in res.rows[: a.limit or 50]:
            t.add_row(*[f"{v:.4f}" if isinstance(v, float) else str(v) for v in r.values()])
        console.print(t)
    if a.json:
        print(json.dumps(res.to_dict(), ensure_ascii=False, default=str, indent=2))
    return 0


def cmd_check(a) -> int:
    from semantic.consistency import run_consistency

    out = run_consistency(a.domain, engine=a.engine)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if out.get("ok") else 1


def cmd_cards(a) -> int:
    from metric_platform.build import build_all

    print(json.dumps(build_all(), ensure_ascii=False, indent=2))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(prog="ml")
    sub = ap.add_subparsers(dest="cmd", required=True)

    m = sub.add_parser("metrics")
    m.add_argument("--domain", default="game", choices=available_domains())
    m.add_argument("--json", action="store_true")
    m.set_defaults(fn=cmd_metrics)

    c = sub.add_parser("card")
    c.add_argument("metric")
    c.add_argument("--domain", default="game", choices=available_domains())
    c.set_defaults(fn=cmd_card)

    q = sub.add_parser("query")
    q.add_argument("query")
    q.add_argument("--domain", default="game", choices=available_domains())
    q.add_argument("--engine", default="serving", choices=["serving", "spark", "fixture"])
    q.add_argument("--show-sql", action="store_true")
    q.add_argument("--dry-run", action="store_true")
    q.add_argument("--limit", type=int, default=0)
    q.add_argument("--json", action="store_true")
    q.set_defaults(fn=cmd_query)

    e = sub.add_parser("explain")
    e.add_argument("query")
    e.add_argument("--domain", default="game", choices=available_domains())
    e.set_defaults(fn=lambda a: cmd_query(argparse.Namespace(**{**vars(a), "engine": "fixture", "show_sql": True,
                                                               "dry_run": True, "limit": 0, "json": True})))

    ck = sub.add_parser("check")
    ck.add_argument("--domain", default="video", choices=available_domains())
    ck.add_argument("--engine", default="serving")
    ck.set_defaults(fn=cmd_check)

    cs = sub.add_parser("cards")
    cs.set_defaults(fn=cmd_cards)

    a = ap.parse_args()
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
