from lineage.extract import ColumnRef, LineageGraph, column_lineage, impact


def test_lineage_cte_case_window_and_union():
    schema = {"a": {"x": "INT", "y": "INT"}, "b": {"x": "INT", "z": "INT"}}
    sql = """WITH c AS (SELECT x, CASE WHEN y > 0 THEN y ELSE 0 END AS yy FROM a)
             SELECT x, SUM(yy) OVER (PARTITION BY x) AS s FROM c"""
    edges = column_lineage(sql, "duckdb", schema, target="out.t")
    assert any(e.src.column == "y" and e.dst.column == "s" and e.transform == "window" for e in edges)
    union = "SELECT x FROM a UNION ALL SELECT x FROM b"
    edges = column_lineage(union, "duckdb", schema, target="out.u")
    assert {e.src.table for e in edges} == {"a", "b"}


def test_select_star_expands_with_schema():
    edges = column_lineage("SELECT * FROM a", "duckdb", {"a": {"x": "INT", "y": "INT"}}, target="out.t")
    assert {(e.src.column, e.dst.column) for e in edges} == {("x", "x"), ("y", "y")}


def test_impact_traverses_to_metrics_and_dashboards():
    a, b, c = ColumnRef("a", "x"), ColumnRef("b", "y"), ColumnRef("c", "z")
    graph = LineageGraph([], {"m": [c]}, {"dashboard": ["m"]}, {"qa": ["m"]})
    graph.add_edges([__import__("lineage.extract", fromlist=["ColumnEdge"]).ColumnEdge(a, b, "identity"),
                     __import__("lineage.extract", fromlist=["ColumnEdge"]).ColumnEdge(b, c, "expression")])
    report = impact(a, graph)
    assert report.metrics == ["m"] and report.dashboards == ["dashboard"] and report.qa_templates == ["qa"]
