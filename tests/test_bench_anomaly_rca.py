import json

import numpy as np
import pandas as pd
import pytest

from bench import squeeze, tsb_ad


def test_tsb_point_metrics():
    result = tsb_ad.point_metrics([0, 1, 1, 0], [1, 1, 0, 0])
    assert result == {"tp": 1, "fp": 1, "fn": 1, "precision": 0.5, "recall": 0.5, "f1": 0.5}
    assert tsb_ad.point_metrics([0, 0], [0, 0])["f1"] == 0.0
    assert tsb_ad.point_metrics([1, 1], [1, 1])["f1"] == 1.0


def test_tsb_range_metrics_perfect_and_empty_inputs():
    labels = np.array([0, 0, 1, 1, 1, 0, 0])
    scores = labels.astype(float)
    assert tsb_ad.range_auc_pr(labels, scores, max_window=0) == pytest.approx(1.0)
    # Extended buffers soften overlap recall through VUS-PR's P_new denominator.
    assert 0.7 < tsb_ad.vus_pr(labels, scores, max_window=4) <= 1.0
    # A small scoring lag still overlaps the truth; disjoint detections do not.
    lagged = np.array([0, 0, 0, 1, 1, 1, 0])
    disjoint = np.array([1, 1, 0, 0, 0, 1, 1])
    assert tsb_ad.range_auc_pr(labels, lagged, max_window=4) > 0.5
    assert tsb_ad.range_auc_pr(labels, lagged, max_window=4) > tsb_ad.range_auc_pr(labels, disjoint, max_window=4)
    for metric in (tsb_ad.point_metrics, tsb_ad.range_auc_pr, tsb_ad.vus_pr):
        with pytest.raises(ValueError):
            metric([], [])
    with pytest.raises(ValueError):
        tsb_ad.range_auc_pr([0, 1], [0.0])
    with pytest.raises(ValueError):
        tsb_ad.vus_pr([0, 0], [0.1, 0.2])
    with pytest.raises(ValueError):
        tsb_ad.vus_pr([0, 1], [0.0, np.nan])


def test_tsb_load_requires_labels_and_rejects_all_normal(tmp_path):
    data = tmp_path / "series.csv"
    pd.DataFrame({"timestamp": pd.date_range("2026-01-01", periods=4), "value": [1, 2, 3, 4]}).to_csv(data, index=False)
    with pytest.raises(ValueError, match="missing anomaly labels"):
        tsb_ad.load_series(data)
    labels = tmp_path / "labels.csv"
    pd.DataFrame({"timestamp": pd.date_range("2026-01-01", periods=4), "Label": [0, 0, 0, 0]}).to_csv(labels, index=False)
    with pytest.raises(ValueError, match="no anomaly"):
        tsb_ad.load_series(data, labels)
    pd.DataFrame({"Label": [0, 1, 0, 0]}).to_csv(labels, index=False)
    _, truth, source = tsb_ad.load_series(data, labels)
    assert truth.tolist() == [0, 1, 0, 0]
    assert source == str(labels)


def test_tsb_official_format_and_timestamp_alignment(tmp_path):
    data = tmp_path / "official.csv"
    pd.DataFrame({"Data": [1, 2, 9, 4], "Label": [0, 0, 1, 0]}).to_csv(data, index=False)
    frame, truth, _ = tsb_ad.load_series(data)
    assert frame["value"].tolist() == [1, 2, 9, 4]
    assert truth.tolist() == [0, 0, 1, 0]

    data2 = tmp_path / "timestamped.csv"
    labels2 = tmp_path / "labels.csv"
    times = pd.date_range("2026-01-01", periods=4)
    pd.DataFrame({"timestamp": times[::-1], "value": [4, 9, 2, 1]}).to_csv(data2, index=False)
    pd.DataFrame({"timestamp": times, "Label": [0, 0, 1, 0]}).to_csv(labels2, index=False)
    frame2, truth2, _ = tsb_ad.load_series(data2, labels2)
    assert frame2["value"].tolist() == [1, 2, 9, 4]
    assert truth2.tolist() == [0, 0, 1, 0]


def test_tsb_evaluate_is_deterministic_and_writes_runcard(tmp_path):
    data = tmp_path / "series.csv"
    labels = tmp_path / "labels.csv"
    rng = np.random.default_rng(11)
    values = 10 + np.sin(np.arange(42)) + rng.normal(0, 0.03, 42)
    values[30:33] += 12
    pd.DataFrame({"Data": values, "Label": [0] * 30 + [1] * 3 + [0] * 9}).to_csv(data, index=False)
    pd.DataFrame({"Label": [0] * 30 + [1] * 3 + [0] * 9}).to_csv(labels, index=False)
    first = tsb_ad.evaluate(data, labels, period=7, max_window=4, out_dir=tmp_path / "run1")
    second = tsb_ad.evaluate(data, labels, period=7, max_window=4, out_dir=tmp_path / "run2")
    assert first["status"] == "completed"
    for key in ("point_f1", "range_auc_pr", "vus_pr"):
        assert first["metrics"][key]["value"] == pytest.approx(second["metrics"][key]["value"])
    assert first["metrics"]["runtime_ms"]["value"] >= 0
    assert 0 <= first["metrics"]["vus_pr"]["value"] <= 1
    assert json.loads((tmp_path / "run1" / "latest.json").read_text(encoding="utf-8"))["benchmark"] == "tsb_ad"


def test_tsb_failed_missing_label_run_is_not_completed(tmp_path):
    data = tmp_path / "series.csv"
    pd.DataFrame({"Data": [1, 2, 3]}).to_csv(data, index=False)
    with pytest.raises(ValueError, match="missing anomaly labels"):
        tsb_ad.evaluate(data, out_dir=tmp_path / "failed")
    card = json.loads((tmp_path / "failed" / "latest.json").read_text(encoding="utf-8"))
    assert card["status"] == "failed"
    assert "vus_pr" not in card["metrics"]


def panel():
    return pd.DataFrame({
        "timestamp": pd.date_range("2026-01-01", periods=6, freq="h"),
        "region": ["CN", "SEA"] * 3,
        "service": ["api", "worker"] * 3,
        "requests": [10, 10, 10, 10, 10, 100],
    })


def test_squeeze_set_f1_and_explicit_window():
    assert squeeze._set_f1({"region=SEA"}, {"region=SEA"}) == 1.0
    assert squeeze._set_f1({"region=SEA"}, {"region=CN"}) == 0.0
    assert squeeze._set_f1(set(), set()) == 1.0
    result = squeeze.localize(panel(), "4,5", ["region"])
    assert result["root_causes"] == [{"root_cause": "region=SEA", "dimension": "region", "value": "SEA"}]
    assert result["change_point"]["source"] == "explicit:position"
    assert result["change_point"]["baseline_start"] == "2026-01-01 02:00:00"


def test_squeeze_uses_adtributor_and_combo_search():
    result = squeeze.localize(panel(), "4,5", ["region", "service"])
    causes = {item["root_cause"] for item in result["root_causes"]}
    assert "region=SEA" in causes
    assert "service=worker" in causes


def test_squeeze_numeric_wide_table_uses_kpi_names_as_candidates():
    frame = pd.DataFrame({
        "timestamp": pd.date_range("2026-01-01", periods=6, freq="h"),
        "cpu": [1, 1, 1, 1, 1, 9],
        "memory": [2, 2, 2, 2, 2, 2],
    })
    result = squeeze.localize(frame, "4,5")
    assert result["dims"] == ["kpi"]
    assert [item["root_cause"] for item in result["root_causes"]] == ["kpi=cpu"]


def test_squeeze_missing_or_invalid_window_never_inferred():
    with pytest.raises(ValueError, match="missing change point"):
        squeeze.localize(panel(), None)
    with pytest.raises(ValueError, match="baseline"):
        squeeze.localize(panel(), "0,1")
    with pytest.raises(ValueError, match="outside"):
        squeeze.localize(panel(), "4,9")
    with pytest.raises(ValueError, match="START,END"):
        squeeze.localize(panel(), "2026-01-05")


def test_squeeze_evaluate_scored_unscored_and_deterministic(tmp_path):
    data = tmp_path / "case.csv"
    labels = tmp_path / "truth.json"
    panel().to_csv(data, index=False)
    labels.write_text(json.dumps({"case": ["region=SEA"]}), encoding="utf-8")
    scored = squeeze.evaluate(data, "4,5", ["region"], labels, tmp_path / "scored")
    assert scored["metrics"]["root_cause_f1"]["value"] == 1.0
    assert scored["metrics"]["scored"]["value"] is True
    again = squeeze.evaluate(data, "4,5", ["region"], labels, tmp_path / "again")
    assert scored["metrics"]["root_cause_f1"] == again["metrics"]["root_cause_f1"]
    unscored = squeeze.evaluate(data, "4,5", ["region"], None, tmp_path / "unscored")
    assert unscored["metrics"]["scored"]["value"] is False
    assert "root_cause_f1" not in unscored["metrics"]
    assert any("UNSCORED" in note for note in unscored["notes"])
    artifact = json.loads((tmp_path / "unscored" / "localization.json").read_text(encoding="utf-8"))
    assert artifact["cases"][0]["scored"] is False
    assert artifact["cases"][0]["root_causes"][0]["root_cause"] == "region=SEA"


def test_squeeze_missing_truth_and_change_point_fail_closed(tmp_path):
    data = tmp_path / "case.csv"
    panel().to_csv(data, index=False)
    with pytest.raises(ValueError, match="no annotated or explicit change point"):
        squeeze.evaluate(data, out_dir=tmp_path / "no_window")
    labels = tmp_path / "truth.json"
    labels.write_text(json.dumps({"other_case": ["region=SEA"]}), encoding="utf-8")
    with pytest.raises(ValueError, match="truth is missing"):
        squeeze.evaluate(data, "4,5", ["region"], labels, tmp_path / "no_truth")
    card = json.loads((tmp_path / "no_window" / "latest.json").read_text(encoding="utf-8"))
    assert card["status"] == "failed"


def test_squeeze_manifest_and_annotated_windows(tmp_path):
    first, second = tmp_path / "a.csv", tmp_path / "b.csv"
    panel().to_csv(first, index=False)
    panel().to_csv(second, index=False)
    manifest = tmp_path / "cases.json"
    manifest.write_text(json.dumps({"cases": [
        {"id": "a", "data": "a.csv", "change_point": "4,5", "dims": ["region"]},
        {"id": "b", "data": "b.csv", "dims": ["region"]},
    ]}), encoding="utf-8")
    labels = tmp_path / "labels.json"
    labels.write_text(json.dumps({"cases": [
        {"case_id": "a", "root_causes": ["region=SEA"], "change_point": "4,5"},
        {"case_id": "b", "root_causes": ["region=SEA"], "change_point": "4,5"},
    ]}), encoding="utf-8")
    result = squeeze.evaluate(manifest, labels=labels, out_dir=tmp_path / "manifest_run")
    assert result["metrics"]["cases"]["value"] == 2
    assert result["metrics"]["root_cause_f1"]["value"] == 1.0
    localization = json.loads((tmp_path / "manifest_run" / "localization.json").read_text(encoding="utf-8"))
    assert localization["cases"][0]["change_point"]["source"] == "manifest:position"
    assert localization["cases"][1]["change_point"]["source"] == "annotation:position"
