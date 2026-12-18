import json
import os
import subprocess
import zipfile
from pathlib import Path
from types import SimpleNamespace
from urllib.error import URLError

import duckdb
import pytest
import yaml

from bench import nexmark
from bench import opendota_reconcile as opendota


def _serving_db(path):
    con = duckdb.connect(str(path))
    con.execute("CREATE SCHEMA lake; CREATE SCHEMA lake.dwd")
    con.execute("CREATE TABLE lake.dwd.dota_player_match (match_id BIGINT, hero_id INTEGER, win BOOLEAN, dt DATE)")
    con.executemany(
        "INSERT INTO lake.dwd.dota_player_match VALUES (?, ?, ?, ?)",
        [(1, 1, True, "2026-01-01"), (1, 2, False, "2026-01-01"),
         (2, 1, True, "2026-01-02"), (3, 1, False, "2026-01-03")],
    )
    con.close()


def _reference(path):
    payload = [
        {"id": 1, "localized_name": "Hero One", "1_pick": 2, "1_win": 1,
         "2_pick": 4, "2_win": 3, "pro_pick": 1000, "pro_win": 900},
        {"id": 2, "localized_name": "Hero Two", "3_pick": 2, "3_win": 0},
    ]
    path.write_text(json.dumps(payload), encoding="utf-8")
    return payload


def test_opendota_aggregates_by_hero_and_writes_details_and_run_card(tmp_path):
    db = tmp_path / "serving.duckdb"
    reference = tmp_path / "heroStats.json"
    out = tmp_path / "run"
    _serving_db(db)
    _reference(reference)

    result = opendota.run(db, reference, out)

    assert result["status"] == "completed"
    assert result["metrics"]["local_scope"]["value"]["total_player_picks"] == 4
    assert result["metrics"]["local_scope"]["value"]["total_matches"] == 3
    assert result["metrics"]["local_scope"]["value"]["first_dt"] == "2026-01-01"
    assert result["metrics"]["local_scope"]["value"]["last_dt"] == "2026-01-03"
    assert result["metrics"]["compared_heroes"]["value"] == 2
    assert result["metrics"]["items_over_0_5pp"]["value"] == 0
    assert result["metrics"]["target_met"]["value"] is True
    assert len(result["notes"]) >= 3
    assert any("pro/non-pro" in note for note in result["notes"])
    assert any("time window" in note for note in result["notes"])
    details = json.loads((out / "heroes.json").read_text(encoding="utf-8"))
    assert details[0]["local_picks"] == 3
    assert details[0]["local_win_rate"] == pytest.approx(2 / 3)
    assert details[0]["local_pick_rate"] == pytest.approx(3 / 4)
    assert details[0]["reference_picks"] == 6
    assert details[0]["reference_win_rate"] == pytest.approx(2 / 3)
    assert details[0]["win_rate_diff_pp"] == pytest.approx(0)
    assert details[0]["pick_rate_diff_pp"] == pytest.approx(0)
    assert details[1]["local_win_rate"] == 0
    assert details[1]["reference_win_rate"] == 0


def test_hero_stats_reference_parsing_excludes_pro_and_supports_envelopes(tmp_path):
    payload = _reference(tmp_path / "heroes.json")
    heroes, summary = opendota.parse_hero_stats({"result": payload})

    assert summary["field_source"] == "opendota_brackets_1_to_8_non_pro"
    assert summary["total_non_pro_picks"] == 8
    assert heroes[1]["reference_picks"] == 6
    assert heroes[1]["reference_wins"] == 4
    assert heroes[1]["reference_pick_rate"] == pytest.approx(0.75)
    assert heroes[1]["pro_picks_excluded"] == 1000
    assert heroes[1]["pro_wins_excluded"] == 900


def test_hero_stats_reference_rejects_duplicate_and_invalid_counts():
    with pytest.raises(ValueError, match="duplicate hero id"):
        opendota.parse_hero_stats([{"id": 1, "pick": 2, "win": 1}, {"id": 1, "pick": 2, "win": 1}])
    with pytest.raises(ValueError, match="wins.*exceed picks"):
        opendota.parse_hero_stats([{"id": 1, "pick": 1, "win": 2}])
    with pytest.raises(ValueError, match="no non-pro pick/win"):
        opendota.parse_hero_stats([{"id": 1, "pro_pick": 10, "pro_win": 5}])


def test_opendota_api_failure_writes_failed_card_without_details(tmp_path, monkeypatch):
    db = tmp_path / "serving.duckdb"
    out = tmp_path / "run"
    _serving_db(db)

    def fail(*args, **kwargs):
        raise URLError("offline")

    monkeypatch.setattr(opendota, "urlopen", fail)
    with pytest.raises(RuntimeError, match="API failed"):
        opendota.run(db, None, out)

    card = json.loads((out / "latest.json").read_text(encoding="utf-8"))
    assert card["status"] == "failed"
    assert "API failed" in card["error"]
    assert not (out / "heroes.json").exists()
    assert card["metrics"] == {}


def test_opendota_missing_database_fails_before_api(tmp_path, monkeypatch):
    def unexpected(*args, **kwargs):
        raise AssertionError("API must not be called when the database is missing")

    monkeypatch.setattr(opendota, "urlopen", unexpected)
    with pytest.raises(FileNotFoundError, match="serving DuckDB not found"):
        opendota.run(tmp_path / "missing.duckdb", None, tmp_path / "run")
    card = json.loads((tmp_path / "run" / "latest.json").read_text(encoding="utf-8"))
    assert card["status"] == "failed"


def _jar_with_main(path):
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("com/github/nexmark/flink/Benchmark.class", b"test-placeholder")


def test_nexmark_missing_jar_and_flink_home_are_errors(tmp_path, monkeypatch):
    monkeypatch.delenv("NEXMARK_JAR", raising=False)
    monkeypatch.delenv("FLINK_HOME", raising=False)
    with pytest.raises(FileNotFoundError, match="Nexmark jar is required"):
        nexmark.run(None, None, ["q0"], 100, tmp_path / "sink", tmp_path / "run")

    jar = tmp_path / "nexmark.jar"
    _jar_with_main(jar)
    with pytest.raises(FileNotFoundError, match="FLINK_HOME is required"):
        nexmark.run(jar, None, ["q0"], 100, tmp_path / "sink", tmp_path / "run")

    with pytest.raises(FileNotFoundError, match="Flink standalone installation not found"):
        nexmark.run(jar, tmp_path / "missing-flink", ["q0"], 100, tmp_path / "sink", tmp_path / "run")


def test_nexmark_rejects_non_official_or_empty_jar(tmp_path):
    empty = tmp_path / "empty.jar"
    empty.touch()
    with pytest.raises(ValueError, match="empty"):
        nexmark._validate_jar(empty)
    fake = tmp_path / "fake.jar"
    with zipfile.ZipFile(fake, "w") as archive:
        archive.writestr("other/Main.class", b"placeholder")
    with pytest.raises(ValueError, match="Not an official Nexmark Flink jar"):
        nexmark._validate_jar(fake)


def test_nexmark_orchestrates_official_command_without_claiming_metrics(tmp_path, monkeypatch):
    jar = tmp_path / "nexmark.jar"
    _jar_with_main(jar)
    flink = tmp_path / "flink"
    (flink / "bin").mkdir(parents=True)
    (flink / "conf").mkdir()
    (flink / "conf" / "flink-conf.yaml").write_text("jobmanager.rpc.address: localhost\n", encoding="utf-8")
    (flink / "bin" / ("flink.cmd" if os.name == "nt" else "flink")).touch()
    distribution = tmp_path / "nexmark-flink"
    (distribution / "conf").mkdir(parents=True)
    (distribution / "queries").mkdir()
    (distribution / "conf" / "nexmark.yaml").write_text("nexmark.metric.reporter.host: localhost\n", encoding="utf-8")
    (distribution / "queries" / "q0.sql").write_text("SELECT 1;\n", encoding="utf-8")
    seen = {}

    def fake_run(command, **kwargs):
        seen["command"] = command
        staged = Path(command[-1])
        output = staged / "data" / "output" / "result.csv"
        output.parent.mkdir(parents=True)
        output.write_text("id\n1\n", encoding="utf-8")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(nexmark, "subprocess", SimpleNamespace(run=fake_run, TimeoutExpired=subprocess.TimeoutExpired))
    result = nexmark.run(jar, flink, ["q0"], 100, tmp_path / "sink", tmp_path / "run", distribution, failures=3)

    assert seen["command"][1:4] == ["run", "-c", nexmark.MAIN_CLASS]
    assert result["status"] == "completed"
    assert result["metrics"]["failures_requested"]["value"] == 3
    assert result["metrics"]["failures_injected"]["value"] == 0
    assert result["metrics"]["failure_recovery_verified"]["value"] is False
    assert result["metrics"]["throughput"]["value"] is None
    assert result["metrics"]["replay_diff"]["value"] is None
    config = yaml.safe_load((Path(seen["command"][-1]) / "conf" / "nexmark.yaml").read_text(encoding="utf-8"))
    assert config["nexmark.workload.suite.meta_lens.events.num"] == 100
    assert config["nexmark.workload.suite.meta_lens.queries"] == "q0"


def test_nexmark_replay_diff_is_explicit_and_multiset_based(tmp_path):
    actual = tmp_path / "actual.csv"
    replay = tmp_path / "replay.csv"
    actual.write_text("id,value\n1,a\n1,a\n2,b\n", encoding="utf-8")
    replay.write_text("id,value\n2,b\n1,a\n1,a\n", encoding="utf-8")
    assert nexmark.replay_diff([actual], replay)["equal"] is True

    replay.write_text("id,value\n2,b\n1,a\n3,c\n", encoding="utf-8")
    result = nexmark.replay_diff([actual], replay)
    assert result["matched_rows"] == 2
    assert result["missing_replay_rows"] == 1
    assert result["extra_replay_rows"] == 1
    assert result["equal"] is False
    with pytest.raises(ValueError, match="produced no CSV"):
        nexmark.replay_diff([], replay)
