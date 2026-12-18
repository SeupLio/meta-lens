import pytest

from agent.tools import SemanticTools, assert_safe_toolset
from agent.verifier import verify_report
from agent.workflow import answer_metric_question


def test_verifier_accepts_rounding_percent_and_units():
    rows = {"q1": [{"win_rate": 0.5234, "picks": 12345}]}
    assert verify_report("胜率 52.3% [q:q1:0:win_rate]", rows).ok
    assert verify_report("选取 1.23万 [q:q1:0:picks]", rows).ok
    assert verify_report("胜率 52% [q:q1:0:win_rate]", rows).ok
    assert verify_report("曝光 12,345 次 [q:q1:0:picks]", rows).ok
    assert verify_report("曝光 12,345次[q:q1:0:picks]", rows).ok


def test_verifier_blocks_fabricated_uncited_and_unknown():
    rows = {"q1": [{"v": 10}]}
    assert not verify_report("数值 11 [q:q1:0:v]", rows).ok
    assert not verify_report("数值 10", rows).ok
    assert not verify_report("数值 10 [q:missing:0:v]", rows).ok


def test_render_chart_outputs_real_svg_from_query():
    class Result:
        query_id = "q1"
        rows = [{"day": "2026-01-01", "clicks": 3}, {"day": "2026-01-02", "clicks": 5}]
    class Ledger:
        def get(self, query_id):
            return Result() if query_id == "q1" else None
    class Session:
        graph = None
        ledger = Ledger()
    out = SemanticTools(Session()).render_chart({"query_id": "q1", "x": "day", "y": "clicks", "type": "line"})
    assert out["rendered"] and out["format"] == "svg"
    assert "<polyline" in out["chart"] and "2026-01-02: 5" in out["chart"]


def test_causal_check_runs_staggered_estimator_without_sql():
    class Session:
        graph = None
    rows = [{"unit": u, "time": t, "y": float(u + t + (2 if u < 2 and t >= 3 else 0)),
             "treat": 3 if u < 2 else None} for u in range(4) for t in range(1, 5)]
    out = SemanticTools(Session()).causal_check({"panel": rows, "method": "staggered", "unit": "unit",
                                                 "time": "time", "outcome": "y", "treat_time": "treat"})
    assert out["method"] == "staggered" and out["group_time"]
    assert out["att"] == pytest.approx(2.0)


def test_toolset_has_no_arbitrary_sql():
    class Session:
        graph = None
    tools = SemanticTools(Session())
    assert_safe_toolset(tools)
    with pytest.raises(ValueError):
        tools.call("execute_sql", {})


def test_answer_metric_question_cites_numeric_group_values_too():
    class Result:
        query_id = "q2"
        rows = [{"video_impression__tab": 2, "impressions": 115},
                {"video_impression__tab": 3, "impressions": 125}]
        sql = "SELECT tab, impressions FROM lake.dwd.video_impression"
        elapsed_ms = 1.0

    class Session:
        graph = None

        def query(self, query, limit=500):
            return Result()

    out = answer_metric_question(Session(), "impressions", ["video_impression__tab"])
    assert out["verified"] is True, out["issues"]
    assert "[q:q2:0:video_impression__tab]" in out["answer"]
    assert "[q:q2:1:impressions]" in out["answer"]


def test_answer_metric_question_cites_each_row_instead_of_misattributing_total():
    class Result:
        query_id = "q1"
        rows = [{"picks": 2}, {"picks": 3}]
        sql = "SELECT picks FROM lake.dwd.dota_player_match"
        elapsed_ms = 1.0

    class Session:
        graph = None

        def query(self, query, limit=500):
            return Result()

    out = answer_metric_question(Session(), "picks")
    assert out["verified"] is True
    assert "[q:q1:0:picks]" in out["answer"]
    assert "[q:q1:1:picks]" in out["answer"]
    assert "合计" not in out["answer"]


def test_decompose_ratio_queries_two_explicit_periods():
    class Result:
        sql = "SELECT segment, clicks, impressions FROM lake.dwd.video_impression"
        elapsed_ms = 1.0

        def __init__(self, query_id, rows):
            self.query_id = query_id
            self.rows = rows

    class Session:
        graph = None

        def query(self, query, limit=10000):
            if query.time.start == "2022-04-01":
                return Result("q-base", [{"tab": 1, "clicks": 10, "impressions": 100}])
            return Result("q-cur", [{"tab": 1, "clicks": 20, "impressions": 100}])

    tools = SemanticTools(Session())
    out = tools.decompose_ratio({
        "numerator": "clicks",
        "denominator": "impressions",
        "segment": "tab",
        "base_range": {"dimension": "video_impression__dt", "grain": "day", "start": "2022-04-01", "end": "2022-04-07"},
        "cur_range": {"dimension": "video_impression__dt", "grain": "day", "start": "2022-04-08", "end": "2022-04-14"},
    })
    assert [q["query_id"] for q in out["source_queries"]] == ["q-base", "q-cur"]
    assert out["decomposition"][0]["total"] == pytest.approx(0.10)


def test_decompose_ratio_requires_both_periods():
    class Session:
        graph = None

    with pytest.raises(ValueError, match="requires base_range"):
        SemanticTools(Session()).decompose_ratio({
            "numerator": "clicks", "denominator": "impressions", "segment": "tab",
        })
