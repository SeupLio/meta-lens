import json
from pathlib import Path

import pandas as pd
import pytest

from bench.common import RunCard
from bench.raha_baran import evaluate as evaluate_raha
from bench.semantic_differential import generate_queries, _result_equal
from bench.causal_reproduce import acic
from bench.lineage_perturbation import _norm, _signature


def test_run_card_persists_evidence(tmp_path):
    card = RunCard("unit", "T3", tmp_path)
    source = tmp_path / "source.txt"
    source.write_text("evidence", encoding="utf-8")
    card.dataset("source", source, rows=1)
    card.metric("score", 1.0)
    card.artifact(source)
    result = card.finish()
    assert result["status"] == "completed"
    assert result["datasets"][0]["sha256"]
    assert result["metrics"]["score"]["value"] == 1.0
    assert json.loads((tmp_path / "latest.json").read_text(encoding="utf-8"))["benchmark"] == "unit"


def test_raha_cell_metrics(tmp_path):
    dirty = pd.DataFrame({"a": [1, 2, None], "b": ["x", "y", "z"]})
    clean = pd.DataFrame({"a": [1, 9, None], "b": ["x", "y", "z"]})
    pred = pd.DataFrame({"a": [False, True, False], "b": [False, False, False]})
    paths = [tmp_path / n for n in ("dirty.csv", "clean.csv", "pred.csv")]
    dirty.to_csv(paths[0], index=False)
    clean.to_csv(paths[1], index=False)
    pred.to_csv(paths[2], index=False)
    result = evaluate_raha(*paths, tmp_path / "run")
    assert result["metrics"]["cell_precision"]["value"] == 1.0
    assert result["metrics"]["cell_recall"]["value"] == 1.0
    assert result["metrics"]["cell_f1"]["value"] == 1.0


def test_query_generation_is_deterministic_and_valid_shaped():
    a = generate_queries("game", 50, seed=7)
    b = generate_queries("game", 50, seed=7)
    assert a == b
    assert len(a) == 50
    assert all(q["metrics"] and isinstance(q.get("group_by", []), list) for q in a)


def test_result_compare_is_order_insensitive():
    assert _result_equal([{"a": 1}, {"a": 2}], [{"a": 2}, {"a": 1}], 1e-9)
    assert not _result_equal([{"a": 1}], [{"a": 2}], 1e-9)


def test_acic_bias_and_coverage(tmp_path):
    path = tmp_path / "estimates.csv"
    pd.DataFrame({"replicate": [1, 2], "estimate": [1.1, 0.8], "ci_low": [0.0, 0.0],
                  "ci_high": [2.0, 2.0], "true_ate": [1.0, 1.0]}).to_csv(path, index=False)
    result = acic(path, tmp_path / "run")
    assert result["metrics"]["ate_bias"]["value"] == pytest.approx(-0.05)
    assert result["metrics"]["ci_coverage"]["value"] == 1.0


def test_perturbation_normalization_handles_null_and_nan():
    assert _norm(float("nan")) is None
    assert _signature([(None, 1), (2, 3)], ["a", "b"], ["a"]) == [(None,), (2,)]
