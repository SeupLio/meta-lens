"""Prove the P0 regression tests fail when the original root causes return.

Each mutant is installed only for one check batch and restored in ``finally``.
The script exits non-zero unless the baseline is clean, every declared target
check fails for its mutant, and all patched objects are restored.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "runs" / "p0_mutation.json"


def _load(name: str, relative: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


agent_tests = _load("p0_agent_tests", "tests/test_agent.py")
compiler_tests = _load("p0_compiler_tests", "semantic/tests/test_compiler.py")

import agent.workflow as workflow  # noqa: E402
from agent.tools import SemanticTools  # noqa: E402
from semantic.compiler import MetricCompiler  # noqa: E402
from semantic.loader import load_domain  # noqa: E402

CHECKS = {
    "row_citation": agent_tests.test_answer_metric_question_cites_each_row_instead_of_misattributing_total,
    "ratio_two_periods": agent_tests.test_decompose_ratio_queries_two_explicit_periods,
    "ratio_requires_periods": agent_tests.test_decompose_ratio_requires_both_periods,
    "filter_reachability": lambda: compiler_tests.test_unreachable_filter_is_rejected_instead_of_silently_dropped(
        MetricCompiler(load_domain("game"))
    ),
    "time_reachability": compiler_tests.test_unreachable_time_is_rejected_instead_of_silently_dropped,
    "retention_constraints": lambda: compiler_tests.test_retention_rejects_unsupported_constraints(
        MetricCompiler(load_domain("game"))
    ),
}


def run_checks(names: list[str]) -> dict[str, str]:
    outcomes = {}
    for name in names:
        try:
            CHECKS[name]()
        except (KeyboardInterrupt, SystemExit):
            raise
        except BaseException as exc:  # pytest.fail.Exception derives from BaseException
            outcomes[name] = f"FAIL: {type(exc).__name__}: {exc}"
        else:
            outcomes[name] = "PASS"
    return outcomes


def old_answer_metric_question(session, metric: str, dims=None, time=None):
    tools = SemanticTools(session)
    result = tools.query_metrics({"query": {"metrics": [metric], "group_by": dims or [], "time": time}, "limit": 500})
    rows = result["rows"]
    total = sum(row[metric] for row in rows)
    return {"answer": f"合计 {total} [q:{result['query_id']}:0:{metric}]", "verified": True}


def old_decompose_ratio(self, args: dict):
    import pandas as pd

    from analysis.rca.ratio_decompose import decompose_ratio

    q = MetricQuery(metrics=[args["numerator"], args["denominator"]],
                    group_by=[args["segment"]], time=args.get("time"))
    res = self.session.query(q, limit=10000)
    frame = pd.DataFrame(res.rows).rename(columns={args["numerator"]: "_base", args["denominator"]: "_cur"})
    out = decompose_ratio(frame, args["segment"], "_base", "_cur")
    return {"decomposition": out.reset_index().to_dict("records")}


from semantic.schema import MetricQuery  # noqa: E402


def main() -> int:
    baseline = run_checks(list(CHECKS))
    baseline_ok = all(value == "PASS" for value in baseline.values())
    mutants = [
        ("cross_row_total_citation", "row_citation", "system"),
        ("single_period_ratio", "ratio_two_periods", "system"),
        ("missing_period_validation", "ratio_requires_periods", "system"),
        ("silent_filter_drop", "filter_reachability", "system"),
        ("silent_time_drop", "time_reachability", "system"),
        ("retention_ignores_constraints", "retention_constraints", "system"),
    ]
    results = []
    originals = {
        "answer": workflow.answer_metric_question,
        "decompose": SemanticTools.decompose_ratio,
        "filter": MetricCompiler._check_filter_reachability,
        "retention": MetricCompiler._check_retention_constraints,
    }
    for mutant_id, target, kind in mutants:
        if mutant_id == "cross_row_total_citation":
            with patch.object(workflow, "answer_metric_question", old_answer_metric_question), \
                    patch.object(agent_tests, "answer_metric_question", old_answer_metric_question):
                outcomes = run_checks([target])
        elif mutant_id == "single_period_ratio" or mutant_id == "missing_period_validation":
            with patch.object(SemanticTools, "decompose_ratio", old_decompose_ratio):
                outcomes = run_checks([target])
        elif mutant_id == "silent_filter_drop" or mutant_id == "silent_time_drop":
            with patch.object(MetricCompiler, "_check_filter_reachability", lambda self, measures, q: None):
                outcomes = run_checks([target])
        else:
            with patch.object(MetricCompiler, "_check_retention_constraints", lambda self, metric, q: None):
                outcomes = run_checks([target])
        results.append({"id": mutant_id, "kind": kind, "target": target,
                        "caught": outcomes[target].startswith("FAIL"), "outcome": outcomes[target]})

    restored = (
        workflow.answer_metric_question is originals["answer"]
        and SemanticTools.decompose_ratio is originals["decompose"]
        and MetricCompiler._check_filter_reachability is originals["filter"]
        and MetricCompiler._check_retention_constraints is originals["retention"]
    )
    survivors = [row["id"] for row in results if not row["caught"]]
    report = {"baseline": baseline, "baseline_ok": baseline_ok, "mutants": results,
              "survivors": survivors, "restored": restored, "ok": baseline_ok and restored and not survivors}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
