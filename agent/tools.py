"""Semantic-only agent tools. There is intentionally no arbitrary-SQL tool."""
from __future__ import annotations

from semantic.schema import MetricQuery


class SemanticTools:
    NAMES = ("list_metrics", "describe_metric", "query_metrics", "detect_anomaly",
             "rca_drilldown", "decompose_ratio", "causal_check", "render_chart")

    def __init__(self, session):
        self.session = session
        self.graph = session.graph

    def call(self, name: str, args: dict) -> dict:
        if name not in self.NAMES:
            raise ValueError(f"tool not in whitelist: {name}")
        return getattr(self, name)(args)

    def list_metrics(self, args: dict) -> dict:
        return {"metrics": [{"name": m.name, "description": m.description, "type": m.type}
                            for m in self.graph.metrics.values()]}

    def describe_metric(self, args: dict) -> dict:
        from metric_platform.cards import build_card
        return build_card(self.graph, args["name"])

    def query_metrics(self, args: dict) -> dict:
        q = MetricQuery.model_validate(args["query"])
        result = self.session.query(q, limit=args.get("limit", 500))
        return {"query_id": result.query_id, "sql": result.sql, "rows": result.rows,
                "row_count": len(result.rows), "elapsed_ms": result.elapsed_ms}

    def detect_anomaly(self, args: dict) -> dict:
        from analysis.anomaly import detect
        result = self.session.ledger.get(args["query_id"])
        if result is None:
            raise ValueError("unknown query_id")
        return {"query_id": result.query_id, **detect(result.rows, args.get("time_col", "dt"), args["value_col"])}

    def rca_drilldown(self, args: dict) -> dict:
        import pandas as pd

        from analysis.rca.adtributor import adtributor
        frames = {}
        for period in ("base", "cur"):
            q = MetricQuery(metrics=[args["metric"]], group_by=args["dims"], time=args[f"{period}_range"])
            res = self.session.query(q, limit=10000)
            frames[period] = pd.DataFrame(res.rows)
        df = frames["base"].merge(frames["cur"], on=args["dims"], how="outer", suffixes=("_b", "_c")).fillna(0)
        df = df.rename(columns={f"{args['metric']}_b": "base", f"{args['metric']}_c": "cur"})
        causes = adtributor(df, args["dims"])
        return {"root_causes": [c.__dict__ for c in causes], "source_queries": list(frames)}

    def decompose_ratio(self, args: dict) -> dict:
        """Decompose a ratio change from two explicit, independently queried periods."""
        import pandas as pd

        from analysis.rca.ratio_decompose import decompose_ratio

        base_range = args.get("base_range")
        cur_range = args.get("cur_range") or args.get("time")
        if not base_range or not cur_range:
            raise ValueError("decompose_ratio requires base_range and cur_range (or time for cur_range)")

        frames: list[pd.DataFrame] = []
        source_queries: list[dict] = []
        for period, time_range in (("base", base_range), ("cur", cur_range)):
            q = MetricQuery(metrics=[args["numerator"], args["denominator"]],
                            group_by=[args["segment"]], time=time_range)
            res = self.session.query(q, limit=10000)
            frame = pd.DataFrame(res.rows)
            if frame.empty:
                raise ValueError(f"{period} period returned no rows")
            required = {args["segment"], args["numerator"], args["denominator"]}
            missing = required - set(frame.columns)
            if missing:
                raise ValueError(f"{period} period missing columns: {sorted(missing)}")
            frame = frame.copy()
            frame["period"] = period
            frames.append(frame)
            source_queries.append({"period": period, "query_id": res.query_id, "row_count": len(frame)})

        df = pd.concat(frames, ignore_index=True)
        out = decompose_ratio(df, args["segment"], args["numerator"], args["denominator"])
        return {"decomposition": out.reset_index().to_dict("records"), "source_queries": source_queries}

    def causal_check(self, args: dict) -> dict:
        """Run DID on a caller-prepared panel obtained from semantic query results.

        The panel is data, not executable SQL. This tool never opens a database or
        accepts a connection string. Only the three documented estimators are
        exposed, with a row cap to avoid accidental resource exhaustion.
        """
        import pandas as pd

        from analysis.causal.did import did_event_study, placebo, staggered_att
        panel = pd.DataFrame(args["panel"])
        if panel.empty or len(panel) > 100_000:
            raise ValueError("panel must contain between 1 and 100000 rows")
        method = args.get("method", "event_study")
        kw = {"unit": args["unit"], "time": args["time"], "y": args["outcome"],
              "treat_time_col": args["treat_time"]}
        if method == "event_study":
            fit = did_event_study(panel, **kw, leads=args.get("leads", 7), lags=args.get("lags", 14),
                                  cluster=args.get("cluster"))
            return {"method": method, "coefs": fit.coefs.to_dict(orient="records"),
                    "pre_trend_pvalue": fit.pre_trend_pvalue, "att": fit.att, "att_ci": list(fit.att_ci)}
        if method == "placebo":
            fit = placebo(panel, **kw, shift_days=args.get("shift_days", -21),
                          leads=args.get("leads", 7), lags=args.get("lags", 14))
            return {"method": method, "coefs": fit.coefs.to_dict(orient="records"),
                    "pre_trend_pvalue": fit.pre_trend_pvalue, "att": fit.att, "att_ci": list(fit.att_ci)}
        if method == "staggered":
            fit = staggered_att(panel, **kw, n_boot=args.get("n_boot", 0), seed=args.get("seed", 42))
            return {"method": method, "group_time": fit.to_dict(orient="records"),
                    "att": fit.attrs["att"], "att_ci": list(fit.attrs["ci"])}
        raise ValueError(f"unsupported causal method: {method}")

    def render_chart(self, args: dict) -> dict:
        """Render a real, dependency-free SVG from an existing semantic query."""
        import html
        result = self.session.ledger.get(args["query_id"])
        if result is None:
            raise ValueError("unknown query_id")
        rows = result.rows[:int(args.get("limit", 50))]
        if not rows:
            raise ValueError("query returned no rows to render")
        x, y = args.get("x"), args.get("y")
        if x not in rows[0] or y not in rows[0]:
            raise ValueError("x and y must name columns in the query result")
        kind = args.get("type", "bar")
        if kind not in ("bar", "line"):
            raise ValueError("chart type must be bar or line")
        values = [float(row[y]) for row in rows]
        labels = [str(row[x]) for row in rows]
        width, height, left, top, plot_w, plot_h = 720, 300, 70, 30, 620, 210
        low, high = min(values + [0.0]), max(values + [0.0])
        span = high - low or 1.0
        def sx(i):
            return left + (i + 0.5) * plot_w / len(rows)
        def sy(v):
            return top + plot_h - (v - low) / span * plot_h
        parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" role="img">',
                 f'<title>{html.escape(str(args.get("title", y)))}</title>',
                 f'<line x1="{left}" y1="{sy(0)}" x2="{left + plot_w}" y2="{sy(0)}" stroke="#9ca3af"/>']
        if kind == "bar":
            bw = plot_w / len(rows) * 0.7
            parts.extend(f'<rect x="{sx(i) - bw / 2:.2f}" y="{min(sy(0), sy(v)):.2f}" width="{bw:.2f}" '
                         f'height="{abs(sy(0) - sy(v)):.2f}" fill="#6366f1"><title>{html.escape(labels[i])}: {v:g}</title></rect>'
                         for i, v in enumerate(values))
        else:
            points = " ".join(f"{sx(i):.2f},{sy(v):.2f}" for i, v in enumerate(values))
            parts.append(f'<polyline points="{points}" fill="none" stroke="#6366f1" stroke-width="2"/>')
            parts.extend(f'<circle cx="{sx(i):.2f}" cy="{sy(v):.2f}" r="3" fill="#6366f1">'
                         f'<title>{html.escape(labels[i])}: {v:g}</title></circle>' for i, v in enumerate(values))
        parts.append('</svg>')
        svg = "".join(parts)
        return {"query_id": result.query_id, "rendered": True, "format": "svg", "chart": svg,
                "rows_rendered": len(rows), "x": x, "y": y}


def assert_safe_toolset(tools: SemanticTools) -> None:
    forbidden = {"execute_sql", "raw_sql", "run_sql", "shell"}
    assert not forbidden.intersection(tools.NAMES)
    assert "query_metrics" in tools.NAMES
