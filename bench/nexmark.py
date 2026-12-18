"""Auditable orchestration for the official Nexmark Flink distribution.

This runner invokes the upstream ``com.github.nexmark.flink.Benchmark`` entry
point. It does not download artifacts, emulate Flink, or report throughput,
latency, checkpoint, failure-recovery, or replay metrics that it did not measure.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import shutil
import subprocess
import time
import zipfile
from collections import Counter
from pathlib import Path
from typing import Any

import yaml

from bench.common import RunCard

MAIN_CLASS = "com.github.nexmark.flink.Benchmark"
QUERIES = [f"q{i}" for i in range(18)]


def _flink_cli(flink_home: Path) -> Path:
    name = "flink.cmd" if os.name == "nt" else "flink"
    cli = flink_home / "bin" / name
    if not cli.is_file() or not (flink_home / "conf" / "flink-conf.yaml").is_file():
        raise FileNotFoundError(
            f"Flink standalone installation not found: {flink_home} "
            f"(expected {cli} and conf/flink-conf.yaml; set FLINK_HOME)"
        )
    return cli


def _validate_jar(path: Path) -> str:
    if not path.is_file():
        raise FileNotFoundError(f"Nexmark jar not found: {path} (set NEXMARK_JAR or pass --nexmark-jar)")
    if path.stat().st_size == 0:
        raise ValueError(f"Nexmark jar is empty: {path}")
    try:
        with zipfile.ZipFile(path) as archive:
            names = set(archive.namelist())
            if f"{MAIN_CLASS.replace('.', '/')}.class" not in names:
                raise ValueError(f"Not an official Nexmark Flink jar: missing {MAIN_CLASS} in {path}")
    except zipfile.BadZipFile as exc:
        raise ValueError(f"Nexmark jar is not a valid jar/zip: {path}") from exc
    return MAIN_CLASS


def _distribution(jar: Path, explicit: Path | None) -> Path:
    candidates = [explicit] if explicit else [jar.parent, jar.parent.parent]
    for candidate in candidates:
        if candidate and (candidate / "conf" / "nexmark.yaml").is_file() and (candidate / "queries").is_dir():
            return candidate
    expected = explicit or jar.parent.parent
    raise FileNotFoundError(
        f"Official Nexmark distribution assets not found under {expected}; "
        "provide --nexmark-home/NEXMARK_HOME containing conf/nexmark.yaml and queries/"
    )


def _stage_distribution(source: Path, destination: Path) -> tuple[Path, Path]:
    destination.mkdir(parents=True, exist_ok=False)
    for name in ("conf", "queries"):
        shutil.copytree(source / name, destination / name)
    config_path = destination / "conf" / "nexmark.yaml"
    config = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    if not isinstance(config, dict):
        raise ValueError(f"Invalid Nexmark configuration object: {source / 'conf' / 'nexmark.yaml'}")
    # Replace suites so q0 does not collide with an upstream TPS-only suite.
    config = {key: value for key, value in config.items() if not key.startswith("nexmark.workload.suite.")}
    config_path.write_text(yaml.safe_dump(config, sort_keys=False, allow_unicode=True), encoding="utf-8")
    return destination, config_path


def _read_csv(path: Path) -> tuple[tuple[str, ...], list[tuple[str, ...]]]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.reader(handle)
        try:
            header = tuple(next(reader))
        except StopIteration as exc:
            raise ValueError(f"CSV is empty: {path}") from exc
        rows = [tuple(row) for row in reader if row and any(value != "" for value in row)]
    if any(len(row) != len(header) for row in rows):
        raise ValueError(f"CSV row width does not match header: {path}")
    return header, rows


def replay_diff(actual_paths: list[Path], replay_path: Path) -> dict[str, Any]:
    """Compare actual sink CSVs with an explicitly supplied batch CSV as multisets."""
    if not actual_paths:
        raise ValueError("--replay-csv was supplied but the sink produced no CSV result")
    if not replay_path.is_file():
        raise FileNotFoundError(f"Replay CSV not found: {replay_path}")
    actual_header: tuple[str, ...] | None = None
    actual_rows: list[tuple[str, ...]] = []
    for path in sorted(actual_paths):
        header, rows = _read_csv(path)
        if actual_header is None:
            actual_header = header
        elif header != actual_header:
            raise ValueError(f"Sink CSV headers differ: {actual_paths[0]} and {path}")
        actual_rows.extend(rows)
    replay_header, replay_rows = _read_csv(replay_path)
    schema_match = actual_header == replay_header
    actual_sorted = sorted(actual_rows)
    replay_sorted = sorted(replay_rows)
    actual_counts = Counter(actual_rows)
    replay_counts = Counter(replay_rows)
    matched_rows = sum((actual_counts & replay_counts).values()) if schema_match else 0
    missing_replay_rows = sum((replay_counts - actual_counts).values()) if schema_match else len(replay_rows)
    unmatched_actual = sum((actual_counts - replay_counts).values()) if schema_match else len(actual_rows)
    return {
        "status": "computed" if schema_match else "schema_mismatch",
        "comparison": "order-insensitive CSV multiset; values compared as text",
        "actual_files": [str(path) for path in sorted(actual_paths)],
        "replay_csv": str(replay_path),
        "schema_match": schema_match,
        "actual_header": actual_header,
        "replay_header": replay_header,
        "actual_rows": len(actual_rows),
        "replay_rows": len(replay_rows),
        "matched_rows": matched_rows,
        "unmatched_actual_rows": unmatched_actual,
        "missing_replay_rows": missing_replay_rows,
        "extra_replay_rows": unmatched_actual,
        "equal": schema_match and actual_sorted == replay_sorted,
    }


def run(nexmark_jar: Path | None, flink_home: Path | None, queries: list[str], events: int, sink: Path,
        out_dir: Path | None = None, nexmark_home: Path | None = None, failures: int = 0,
        replay_csv: Path | None = None, timeout: float = 600.0) -> dict[str, Any]:
    card = RunCard("nexmark", "T1", out_dir)
    started = time.perf_counter()
    try:
        jar = Path(nexmark_jar or os.environ.get("NEXMARK_JAR", "")).expanduser()
        if not str(jar) or str(jar) == ".":
            raise FileNotFoundError("Nexmark jar is required: pass --nexmark-jar or set NEXMARK_JAR")
        flink = Path(flink_home or os.environ.get("FLINK_HOME", "")).expanduser()
        if not str(flink) or str(flink) == ".":
            raise FileNotFoundError("FLINK_HOME is required: set it to a real Flink standalone installation")
        if not queries or any(query not in QUERIES for query in queries):
            raise ValueError(f"queries must be selected from {QUERIES}")
        if len(set(queries)) != len(queries):
            raise ValueError("queries must not contain duplicates")
        if events <= 0:
            raise ValueError("events must be a positive integer")
        if failures < 0:
            raise ValueError("failures must be non-negative")
        if timeout <= 0:
            raise ValueError("timeout must be positive")
        main_class = _validate_jar(jar)
        flink_cli = _flink_cli(flink)
        distribution = _distribution(jar, Path(nexmark_home).expanduser() if nexmark_home else None)
        if replay_csv is not None and not Path(replay_csv).is_file():
            raise FileNotFoundError(f"Replay CSV not found: {replay_csv}")

        stamp = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%S%fZ")
        run_dir = sink.expanduser() / stamp
        run_dir.mkdir(parents=True, exist_ok=False)
        staged, staged_config = _stage_distribution(distribution, run_dir / "runner")
        config = yaml.safe_load(staged_config.read_text(encoding="utf-8")) or {}
        prefix = "nexmark.workload.suite.meta_lens"
        config.update({
            f"{prefix}.queries": ",".join(queries),
            f"{prefix}.events.num": events,
            f"{prefix}.tps": 0,
            f"{prefix}.warmup.duration": "0s",
            f"{prefix}.warmup.events.num": 0,
            "nexmark.metric.monitor.duration": 0,
            "nexmark.metric.reporter.host": "localhost",
        })
        staged_config.write_text(yaml.safe_dump(config, sort_keys=False, allow_unicode=True), encoding="utf-8")
        command = [str(flink_cli), "run", "-c", main_class, str(jar.resolve()),
                   "--queries", ",".join(queries), "--location", str(staged.resolve())]
        command_record = {"argv": command, "query": queries, "events": events, "sink": str(run_dir),
                          "main_class": main_class, "flink_home": str(flink), "nexmark_home": str(distribution)}
        (run_dir / "command.json").write_text(json.dumps(command_record, ensure_ascii=False, indent=2), encoding="utf-8")
        card.dataset("nexmark_jar", jar)
        card.dataset("nexmark_configuration", staged_config)
        card.dataset("command", run_dir / "command.json")
        card.metric("queries", queries)
        card.metric("events_requested", events)
        card.metric("command", command)
        card.metric("failures_requested", failures)
        card.metric("failures_injected", 0)
        card.metric("failure_recovery_verified", False)
        card.metric("throughput", None, reason="not derived from process exit status")
        card.metric("p99_latency", None, reason="not emitted by this adapter")
        card.metric("checkpoint_ms", None, reason="not emitted by this adapter")
        card.metric("replay_diff", None, reason="requires --replay-csv")
        card.note("The upstream Benchmark entry point runs SQL queries via Flink; q6 is excluded upstream and may fail. "
                  "A zero exit code alone is not a performance result.")
        card.note("The upstream standalone interface has no TaskManager fault-injection flag. --failures records intent only; "
                  "no failure recovery is claimed. Use an external cluster controller for a real recovery experiment.")
        if replay_csv is not None:
            card.dataset("batch_replay_csv", replay_csv)
        for query in queries:
            card.dataset(f"{query}_sql", staged / "queries" / f"{query}.sql")

        env = os.environ.copy()
        env["FLINK_HOME"] = str(flink)
        stdout_path, stderr_path = run_dir / "flink.stdout.log", run_dir / "flink.stderr.log"
        exit_code: int | None = None
        try:
            with stdout_path.open("w", encoding="utf-8") as stdout, stderr_path.open("w", encoding="utf-8") as stderr:
                completed = subprocess.run(command, stdout=stdout, stderr=stderr, env=env, timeout=timeout, check=False)
            exit_code = completed.returncode
        except subprocess.TimeoutExpired as exc:
            card.metric("timeout_seconds", timeout)
            card.note("Flink submission timed out; check the standalone cluster for a running job before retrying.")
            raise RuntimeError(f"Nexmark command timed out after {timeout}s") from exc
        finally:
            card.artifact(stdout_path)
            card.artifact(stderr_path)
            card.artifact(run_dir / "command.json")
        card.metric("exit_code", exit_code)
        card.metric("wall_seconds", time.perf_counter() - started)
        if exit_code != 0:
            raise RuntimeError(f"Nexmark/Flink exited with code {exit_code}; see {stderr_path}")

        csv_paths = sorted(path for path in run_dir.rglob("*.csv") if path != replay_csv)
        card.metric("sink_csv_files", len(csv_paths))
        if replay_csv is not None:
            comparison = replay_diff(csv_paths, Path(replay_csv))
            card.metric("replay_diff", comparison)
            artifact = run_dir / "replay_diff.json"
            artifact.write_text(json.dumps(comparison, ensure_ascii=False, indent=2), encoding="utf-8")
            card.artifact(artifact)
        card.note("Only command execution and explicitly supplied CSV replay comparison are reported. "
                  "This run is not evidence of completed official Nexmark performance or fault-recovery certification.")
        return card.finish()
    except Exception as exc:
        card.note("Run failed; no synthetic Nexmark result was produced.")
        card.finish("failed", f"{type(exc).__name__}: {exc}")
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--nexmark-jar", type=Path, default=os.environ.get("NEXMARK_JAR"))
    parser.add_argument("--flink-home", type=Path, default=os.environ.get("FLINK_HOME"))
    parser.add_argument("--nexmark-home", type=Path, default=os.environ.get("NEXMARK_HOME"),
                        help="expanded official nexmark-flink distribution (conf/ and queries/)")
    parser.add_argument("--query", dest="queries", nargs="+", choices=QUERIES, required=True)
    parser.add_argument("--events", type=int, required=True)
    parser.add_argument("--sink", type=Path, required=True, help="root directory for this run's staged assets, logs and sink output")
    parser.add_argument("--failures", type=int, default=0, help="record requested TaskManager failures; does not inject them")
    parser.add_argument("--replay-csv", type=Path, help="explicit batch-recomputed CSV to compare with actual sink CSV output")
    parser.add_argument("--out", type=Path, help="RunCard output directory")
    parser.add_argument("--timeout", type=float, default=600.0)
    args = parser.parse_args(argv)
    try:
        result = run(args.nexmark_jar, args.flink_home, args.queries, args.events, args.sink, args.out,
                     args.nexmark_home, args.failures, args.replay_csv, args.timeout)
    except Exception as exc:
        parser.exit(1, f"Nexmark orchestration failed: {exc}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
