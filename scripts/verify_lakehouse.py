"""湖仓生态验证：Kafka -> Flink SQL -> Paimon 流式管道的证据采集与流批对账。

在服务器上运行（需要 Kafka / Flink 已启动，流式作业已提交）：

    source infra/env.sh
    .venv/bin/python scripts/verify_lakehouse.py --out runs/lakehouse_ecosystem.json

采集内容：
1. Kafka：主题列表、meta_lens_events 事件；
2. Flink：集群 overview、流式作业状态与算子读写指标、checkpoint 数；
3. Paimon：dws_video_stream_minute 的 parquet 文件，按主键语义合并后读取；
4. 流批对账：以 Kafka 事件为唯一事实来源，在批处理侧按 1 分钟 UTC 窗口重算，
   与 Paimon 中已关闭窗口的聚合结果逐行比对（未关闭窗口记为 pending）。
"""
from __future__ import annotations

import argparse
import datetime as dt
import glob
import json
import os
import subprocess
import time
import urllib.request
from collections import Counter
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[1]
PAIMON_TABLE = "meta_lens.db/dws_video_stream_minute"
TOPIC = "meta_lens_events"
WATERMARK_DELAY_MS = 5000
WINDOW_MS = 60_000


def _get(url: str, timeout: int = 8):
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _kafka_home() -> str:
    kafka_home = os.environ.get("KAFKA_HOME", "")
    if not kafka_home:
        default = Path("/mnt/data_disk_2/lipeishuo/tools/kafka_2.13-3.9.1")
        if default.exists():
            kafka_home = str(default)
    return kafka_home


def _kafka_env() -> dict:
    env = os.environ.copy()
    java_bin = Path("/mnt/data_disk_2/lipeishuo/tools/jdk-17/bin")
    if java_bin.exists():
        env["PATH"] = f"{java_bin}:{env.get('PATH', '')}"
    return env


def _kafka_topics(args: list[str]) -> str:
    kafka_home = _kafka_home()
    if not kafka_home:
        return ""
    try:
        out = subprocess.run(
            [f"{kafka_home}/bin/kafka-topics.sh", *args],
            capture_output=True, text=True, timeout=30, env=_kafka_env(),
        )
        return (out.stdout or "").strip()
    except Exception:  # noqa: BLE001
        return ""


def _read_kafka_events(max_messages: int = 300_000) -> list[dict]:
    """从 Kafka 主题读取已有事件（只读，不消费确认）。"""
    kafka_home = _kafka_home()
    if not kafka_home:
        return []
    try:
        out = subprocess.run(
            [f"{kafka_home}/bin/kafka-console-consumer.sh",
             "--bootstrap-server", "127.0.0.1:9092", "--topic", TOPIC,
             "--from-beginning", "--max-messages", str(max_messages), "--timeout-ms", "15000"],
            capture_output=True, text=True, timeout=240, env=_kafka_env(),
        )
    except Exception:  # noqa: BLE001
        return []
    events = []
    for line in (out.stdout or "").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return events


def _load_paimon() -> tuple[int, dict[tuple[str, str, str], dict]]:
    """按 Paimon 主键表语义读取 parquet：同键取最大 sequence，忽略删除标记。

    读取时 Flink 可能正在写新的 parquet 文件（文件尚未写完），
    因此跳过过小文件并对解析失败做短暂重试。
    """
    table_dir = ROOT / "data" / "paimon" / PAIMON_TABLE
    rows = None
    files: list[str] = []
    for _ in range(6):
        files = sorted(
            f for f in glob.glob(str(table_dir / "dt=*" / "bucket-*" / "data-*.parquet"))
            if os.path.getsize(f) > 100
        )
        if not files:
            return 0, {}
        file_list = ", ".join("'" + f.replace("'", "''") + "'" for f in files)
        con = duckdb.connect()
        try:
            rows = con.execute(f"""
                WITH raw AS (
                    SELECT * FROM read_parquet([{file_list}], union_by_name = true)
                ), ranked AS (
                    SELECT CAST(dt AS VARCHAR) AS dt, window_start, video_id,
                           impressions, clicks, long_views, _VALUE_KIND,
                           ROW_NUMBER() OVER (
                               PARTITION BY dt, window_start, video_id
                               ORDER BY _SEQUENCE_NUMBER DESC
                           ) AS rn
                    FROM raw
                )
                SELECT dt, window_start, video_id, impressions, clicks, long_views
                FROM ranked
                WHERE rn = 1 AND _VALUE_KIND IN (0, 2)
                ORDER BY window_start, video_id
            """).fetchall()
            break
        except Exception:  # noqa: BLE001
            rows = None
            time.sleep(2)
        finally:
            con.close()
    if rows is None:
        raise RuntimeError("读取 Paimon parquet 失败：文件可能仍在写入")
    merged: dict[tuple[str, str, str], dict] = {}
    for dt_s, window_start, video_id, impressions, clicks, long_views in rows:
        merged[(str(dt_s), str(window_start), str(video_id))] = {
            "impressions": int(impressions),
            "clicks": int(clicks),
            "long_views": int(long_views),
        }
    return len(files), merged


def batch_recompute(events: list[dict]) -> tuple[dict, dict, int, list[dict]]:
    """按到达顺序模拟 Flink 事件时间窗口，返回 (已关闭窗口, 未关闭窗口, watermark_ms, 迟到事件)。

    Flink 的窗口在 watermark 越过窗口结束时间后关闭；之后到达的同窗口事件被丢弃
    （本项目的侧输出作业会把它们写到迟到事件文件）。因此批处理侧重算必须按 Kafka
    到达顺序维护 watermark，不能直接用全局最大事件时间把迟到事件也算进窗口。
    """
    grouped: dict[tuple[str, str, str], dict] = {}
    late_expected: list[dict] = []
    max_event_ms = 0
    for e in events:
        try:
            event_ms = int(e["event_time"])
            video_id = str(e["video_id"])
        except (KeyError, TypeError, ValueError):
            continue
        prev_max = max_event_ms
        watermark_before = prev_max - WATERMARK_DELAY_MS if prev_max else 0
        start_ms = (event_ms // WINDOW_MS) * WINDOW_MS
        window_end_ms = start_ms + WINDOW_MS
        if video_id == "__watermark__":
            # 水位推进哨兵只用于推进 watermark，不参与业务聚合
            max_event_ms = max(prev_max, event_ms)
            continue
        if watermark_before and window_end_ms <= watermark_before:
            start_dt = dt.datetime.fromtimestamp(start_ms / 1000, tz=dt.UTC)
            late_expected.append({
                "video_id": video_id,
                "user_id": str(e.get("user_id", "")),
                "tab": e.get("tab"),
                "event_type": str(e.get("event_type", "")),
                "event_time": event_ms,
                "window_start": start_dt.strftime("%Y-%m-%d %H:%M"),
            })
            continue
        max_event_ms = max(prev_max, event_ms)
        start_dt = dt.datetime.fromtimestamp(start_ms / 1000, tz=dt.UTC)
        key = (start_dt.strftime("%Y-%m-%d"), start_dt.strftime("%Y-%m-%d %H:%M"), video_id)
        cell = grouped.setdefault(key, {"impressions": 0, "clicks": 0, "long_views": 0})
        event_type = e.get("event_type")
        if event_type == "impression":
            cell["impressions"] += 1
        elif event_type == "click":
            cell["clicks"] += 1
        elif event_type == "long_view":
            cell["long_views"] += 1
    watermark_ms = max_event_ms - WATERMARK_DELAY_MS if max_event_ms else 0
    closed: dict[tuple[str, str, str], dict] = {}
    pending: dict[tuple[str, str, str], dict] = {}
    for key, cell in grouped.items():
        start_ms = int(dt.datetime.strptime(key[1], "%Y-%m-%d %H:%M")
                       .replace(tzinfo=dt.UTC).timestamp() * 1000)
        if start_ms + WINDOW_MS <= watermark_ms:
            closed[key] = cell
        else:
            pending[key] = cell
    return closed, pending, watermark_ms, late_expected


def _late_signature(row: dict) -> tuple:
    return (
        str(row.get("video_id", "")),
        str(row.get("user_id", "")),
        int(row.get("tab")) if row.get("tab") is not None else None,
        str(row.get("event_type", "")),
        int(row.get("event_time", 0)),
    )


def _load_late_side_output() -> tuple[list[dict], int]:
    path = ROOT / "data" / "stream" / "late_events.jsonl"
    if not path.exists():
        return [], 0
    rows: list[dict] = []
    bad = 0
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            bad += 1
            continue
        if isinstance(obj, dict):
            rows.append(obj)
        else:
            bad += 1
    return rows, bad


def collect() -> dict:
    out: dict = {
        "generated_at": dt.datetime.now(dt.UTC).isoformat(),
        "components": {},
        "pipeline": {},
        "result": {},
        "consistency": {},
    }

    # ---- Kafka ----
    topics = _kafka_topics(["--bootstrap-server", "127.0.0.1:9092", "--list"]).splitlines()
    topics = [t.strip() for t in topics if t.strip()]
    out["components"]["kafka"] = {
        "broker": "127.0.0.1:9092",
        "mode": "KRaft",
        "topics": topics,
        "topic_present": TOPIC in topics,
    }

    # ---- Flink ----
    try:
        overview = _get("http://127.0.0.1:8081/overview")
    except Exception as exc:  # noqa: BLE001
        overview = {"error": str(exc)}
    out["components"]["flink"] = overview

    jobs = []
    try:
        jobs = _get("http://127.0.0.1:8081/jobs/overview").get("jobs", [])
    except Exception:  # noqa: BLE001
        pass
    stream_jobs = [
        j for j in jobs
        if "dws_video_stream_minute" in j.get("name", "")
        and "insert-into" in j.get("name", "")
        and j.get("state") == "RUNNING"
    ] or [
        j for j in jobs
        if "dws_video_stream_minute" in j.get("name", "")
        and "insert-into" in j.get("name", "")
    ]
    job_info = None
    if stream_jobs:
        j = stream_jobs[0]
        detail = _get(f"http://127.0.0.1:8081/jobs/{j['jid']}")
        checkpoints = {}
        try:
            checkpoints = _get(f"http://127.0.0.1:8081/jobs/{j['jid']}/checkpoints")
        except Exception:  # noqa: BLE001
            pass
        counts = checkpoints.get("counts") or {}
        job_info = {
            "jid": j["jid"],
            "name": j["name"],
            "state": j["state"],
            "vertices": [
                {
                    "name": v["name"],
                    "status": v["status"],
                    "read_records": v["metrics"].get("read-records"),
                    "write_records": v["metrics"].get("write-records"),
                }
                for v in detail.get("vertices", [])
            ],
            "checkpoints_completed": counts.get("completed"),
            "checkpoints_failed": counts.get("failed"),
            "checkpoints_restored": counts.get("restored"),
        }
    out["pipeline"]["flink_job"] = job_info
    late_jobs = [
        j for j in jobs
        if "late" in j.get("name", "").lower() and j.get("state") == "RUNNING"
    ] or [
        j for j in jobs
        if "late" in j.get("name", "").lower()
    ]
    if late_jobs:
        lj = late_jobs[0]
        try:
            lj_cp = _get(f"http://127.0.0.1:8081/jobs/{lj['jid']}/checkpoints").get("counts", {})
        except Exception:  # noqa: BLE001
            lj_cp = {}
        out["pipeline"]["late_detector_job"] = {
            "jid": lj["jid"],
            "name": lj["name"],
            "state": lj["state"],
            "checkpoints_completed": lj_cp.get("completed"),
            "checkpoints_restored": lj_cp.get("restored"),
        }
    else:
        out["pipeline"]["late_detector_job"] = None

    # ---- Paimon ----
    parquet_files, actual = _load_paimon()
    by_video: dict[str, dict] = {}
    for (_dt, _ws, video_id), cell in actual.items():
        v = by_video.setdefault(video_id, {"impressions": 0, "clicks": 0, "long_views": 0})
        for name in ("impressions", "clicks", "long_views"):
            v[name] += cell[name]
    sample_windows = [
        {"dt": dt_s, "window_start": ws, "video_id": vid, **cell}
        for (dt_s, ws, vid), cell in sorted(actual.items())[:10]
    ]
    actual_totals = {
        name: sum(cell[name] for cell in actual.values())
        for name in ("impressions", "clicks", "long_views")
    }
    out["result"] = {
        "table": "paimon.meta_lens.dws_video_stream_minute",
        "warehouse": str((ROOT / "data" / "paimon" / PAIMON_TABLE).relative_to(ROOT)),
        "parquet_files": parquet_files,
        "rows": len(actual),
        "window_count": len({key[1] for key in actual}),
        "video_count": len(by_video),
        "by_video": dict(sorted(by_video.items())),
        "sample_windows": sample_windows,
        "totals": actual_totals,
    }

    # ---- 流批对账：Kafka 事件重算 vs Paimon 聚合（含迟到侧输出核对） ----
    events = _read_kafka_events()
    expected_closed, expected_pending, watermark_ms, late_expected = batch_recompute(events)
    mismatches = []
    for key, exp in expected_closed.items():
        got = actual.get(key)
        if got != exp:
            mismatches.append({
                "key": {"dt": key[0], "window_start": key[1], "video_id": key[2]},
                "expected": exp, "got": got,
            })
    for key, got in actual.items():
        if key not in expected_closed and key not in expected_pending:
            mismatches.append({
                "key": {"dt": key[0], "window_start": key[1], "video_id": key[2]},
                "reason": "unexpected_row", "got": got,
            })
        elif key in expected_pending:
            mismatches.append({
                "key": {"dt": key[0], "window_start": key[1], "video_id": key[2]},
                "reason": "window_not_closed", "got": got,
            })
    pending_labels = sorted(f"{vid}@{ws}" for (_dt, ws, vid) in expected_pending)
    expected_totals = {
        name: sum(cell[name] for cell in expected_closed.values())
        for name in ("impressions", "clicks", "long_views")
    }
    late_actual, late_bad_lines = _load_late_side_output()
    exp_counter = Counter(_late_signature(r) for r in late_expected)
    act_counter = Counter(_late_signature(r) for r in late_actual)
    missing = exp_counter - act_counter
    extra = act_counter - exp_counter
    late_mismatch_count = sum(missing.values()) + sum(extra.values())
    late_ok = late_mismatch_count == 0 and late_bad_lines == 0
    out["consistency"] = {
        "kafka_events": len(events),
        "watermark_time": dt.datetime.fromtimestamp(watermark_ms / 1000, tz=dt.UTC).isoformat()
        if watermark_ms else None,
        "closed_windows": len(expected_closed),
        "pending_window_count": len(expected_pending),
        "expected_rows": len(expected_closed),
        "paimon_rows": len(actual),
        "expected_totals": expected_totals,
        "paimon_totals": actual_totals,
        "mismatches": mismatches[:50],
        "mismatch_count": len(mismatches),
        "pending_windows": pending_labels[:20],
        "late_expected": len(late_expected),
        "late_side_output": len(late_actual),
        "late_bad_lines": late_bad_lines,
        "late_mismatch_count": late_mismatch_count,
        "late_missing_sample": [list(k) for k in list(missing.keys())[:5]],
        "late_extra_sample": [list(k) for k in list(extra.keys())[:5]],
        "late_ok": late_ok,
        "ok": len(mismatches) == 0 and len(expected_closed) > 0 and len(actual) > 0 and late_ok,
    }
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="runs/lakehouse_ecosystem.json")
    args = ap.parse_args()
    result = collect()
    out_path = Path(args.out)
    if not out_path.is_absolute():
        out_path = ROOT / out_path
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    cons = result["consistency"]
    print(json.dumps({
        "out": str(out_path),
        "kafka_topic": result["components"]["kafka"]["topic_present"],
        "flink_job_state": (result["pipeline"]["flink_job"] or {}).get("state"),
        "kafka_events": cons.get("kafka_events"),
        "paimon_rows": result["result"]["rows"],
        "closed_windows": cons.get("closed_windows"),
        "mismatch_count": cons.get("mismatch_count"),
        "late_expected": cons.get("late_expected"),
        "late_side_output": cons.get("late_side_output"),
        "late_ok": cons.get("late_ok"),
        "consistency_ok": cons.get("ok"),
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
