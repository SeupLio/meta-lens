"""Flink 多次故障恢复 + 迟到侧输出实验。

在服务器上运行（主 SQL 作业与迟到侧输出作业均 RUNNING、Kafka/Flink 在线）：

    .venv/bin/python scripts/fault_recovery.py --out runs/fault_recovery.json --faults 3

流程：
1. 记录故障前的作业状态、checkpoint 与流批对账结果；
2. 连续注入 N 次 TaskManager 故障（kill -9），每次验证新 TaskManager 注册、
   主作业与迟到检测作业都从 checkpoint 恢复并继续推进 checkpoint；
3. 恢复后写入第二批正常事件（01:00）与第三批事件（02:00，含哨兵后的迟到事件）；
4. 等待窗口关闭，核对 Paimon 聚合（仅按时事件）、迟到侧输出文件（仅迟到事件）；
5. 输出完整时间线与恢复/对账证据。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import signal
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.verify_lakehouse import collect  # noqa: E402
from stream.replay_events import generate, produce  # noqa: E402

FLINK = "http://127.0.0.1:8081"
FLINK_HOME = os.environ.get("FLINK_HOME", "/mnt/data_disk_2/lipeishuo/tools/flink-1.20.6")
TOOL_BIN = "/mnt/data_disk_2/lipeishuo/tools/jdk-17/bin"
JOB_KEY = "dws_video_stream_minute"
LATE_KEY = "meta-lens-late-side-output"


def _get(path: str, timeout: int = 8):
    with urllib.request.urlopen(f"{FLINK}{path}", timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _now() -> str:
    return dt.datetime.now(dt.UTC).isoformat()


def _find_job(key: str, prefer_insert: bool = False) -> dict | None:
    try:
        jobs = _get("/jobs/overview").get("jobs", [])
    except Exception:  # noqa: BLE001
        return None
    candidates = [j for j in jobs if key in j.get("name", "") and j.get("state") == "RUNNING"]
    if prefer_insert:
        candidates = [j for j in candidates if "insert-into" in j.get("name", "")]
    if not candidates:
        candidates = [j for j in jobs if key in j.get("name", "")]
    return candidates[0] if candidates else None


def find_job() -> dict | None:
    return _find_job(JOB_KEY, prefer_insert=True)


def find_late_job() -> dict | None:
    return _find_job(LATE_KEY)


def job_state(jid: str) -> str | None:
    try:
        return _get(f"/jobs/{jid}").get("state")
    except Exception:  # noqa: BLE001
        return None


def job_checkpoints(jid: str) -> dict:
    try:
        return _get(f"/jobs/{jid}/checkpoints").get("counts", {})
    except Exception:  # noqa: BLE001
        return {}


def tm_ids() -> list[str]:
    try:
        return [t["id"] for t in _get("/taskmanagers").get("taskmanagers", [])]
    except Exception:  # noqa: BLE001
        return []


def find_tm_pids() -> list[int]:
    proc = subprocess.run(
        ["bash", "-lc", "ps -ef | grep TaskManagerRunner | grep -v grep | awk '{print $2}'"],
        capture_output=True, text=True, timeout=15,
    )
    pids = []
    for token in (proc.stdout or "").split():
        if token.isdigit():
            pids.append(int(token))
    return pids


def start_taskmanager() -> None:
    env = os.environ.copy()
    if Path(TOOL_BIN).exists():
        env["PATH"] = f"{TOOL_BIN}:{env.get('PATH', '')}"
    env["JAVA_HOME"] = str(Path(TOOL_BIN).parent)
    env["FLINK_HOME"] = FLINK_HOME
    subprocess.Popen(
        ["bash", "-lc", f"cd {ROOT} && source infra/env.sh && setsid nohup "
                        f"{FLINK_HOME}/bin/taskmanager.sh start > /tmp/tm-start.log 2>&1 < /dev/null &"],
        env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def wait_for(predicate, timeout_s: int, interval_s: float = 1.0):
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(interval_s)
    return None


def summarize(snapshot: dict) -> dict:
    job = snapshot.get("pipeline", {}).get("flink_job") or {}
    late_job = snapshot.get("pipeline", {}).get("late_detector_job") or {}
    cons = snapshot.get("consistency", {})
    res = snapshot.get("result", {})
    return {
        "job_state": job.get("state"),
        "late_job_state": late_job.get("state"),
        "checkpoints_completed": job.get("checkpoints_completed"),
        "checkpoints_failed": job.get("checkpoints_failed"),
        "checkpoints_restored": job.get("checkpoints_restored"),
        "late_checkpoints_restored": late_job.get("checkpoints_restored"),
        "kafka_events": cons.get("kafka_events"),
        "closed_windows": cons.get("closed_windows"),
        "paimon_rows": res.get("rows"),
        "mismatch_count": cons.get("mismatch_count"),
        "consistency_ok": cons.get("ok"),
        "late_expected": cons.get("late_expected"),
        "late_side_output": cons.get("late_side_output"),
        "late_mismatch_count": cons.get("late_mismatch_count"),
        "late_ok": cons.get("late_ok"),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="runs/fault_recovery.json")
    ap.add_argument("--faults", type=int, default=3)
    ap.add_argument("--wave2-events", type=int, default=10_000)
    ap.add_argument("--wave2-videos", type=int, default=40)
    ap.add_argument("--wave2-minutes", type=int, default=5)
    ap.add_argument("--wave2-seed", type=int, default=7)
    ap.add_argument("--wave2-start", default="2026-12-17T01:00:00Z")
    ap.add_argument("--wave3-events", type=int, default=10_000)
    ap.add_argument("--wave3-videos", type=int, default=40)
    ap.add_argument("--wave3-minutes", type=int, default=5)
    ap.add_argument("--wave3-seed", type=int, default=13)
    ap.add_argument("--wave3-start", default="2026-12-17T02:00:00Z")
    ap.add_argument("--late-events", type=int, default=500)
    ap.add_argument("--late-seed", type=int, default=99)
    ap.add_argument("--late-delay", type=float, default=5.0,
                    help="水位哨兵与迟到事件之间的写入间隔（秒），让 Flink 先发射 watermark 关闭窗口")
    args = ap.parse_args()

    timeline: list[dict] = []

    def mark(event: str, **extra) -> None:
        timeline.append({"at": _now(), "event": event, **extra})

    job = find_job()
    late_job = find_late_job()
    if not job:
        raise SystemExit("未找到运行中的主流式作业")
    if not late_job:
        raise SystemExit("未找到运行中的迟到侧输出作业")
    jid = job["jid"]
    late_jid = late_job["jid"]
    mark("jobs_located", main_jid=jid, late_jid=late_jid, main_state=job.get("state"), late_state=late_job.get("state"))

    before = collect()
    before_summary = summarize(before)
    mark("before_faults", **before_summary)

    faults: list[dict] = []
    initial_tm_ids = tm_ids()
    initial_tm_pids = find_tm_pids()
    for fault_index in range(1, args.faults + 1):
        cp_main_before = job_checkpoints(jid)
        cp_late_before = job_checkpoints(late_jid)
        tm_before = tm_ids()
        tm_pids = find_tm_pids()
        if not tm_pids:
            raise SystemExit(f"第 {fault_index} 次故障：未找到 TaskManager 进程")
        fault = {
            "index": fault_index,
            "at": _now(),
            "taskmanager_pids": tm_pids,
            "taskmanager_ids_before": tm_before,
            "checkpoints_main_before": cp_main_before,
            "checkpoints_late_before": cp_late_before,
        }
        mark("fault_start", index=fault_index, tm_ids=tm_before, pids=tm_pids)

        for pid in tm_pids:
            try:
                os.kill(pid, signal.SIGKILL)
                mark("taskmanager_killed", index=fault_index, pid=pid)
            except ProcessLookupError:
                mark("taskmanager_already_gone", index=fault_index, pid=pid)

        # 全程轮询两个作业的状态迁移（主作业与迟到作业），不阻塞故障注入流程
        state_timeline: list[dict] = []
        stop_poll = threading.Event()

        def _poll(jid=jid, late_jid=late_jid, state_timeline=state_timeline, stop_poll=stop_poll):
            last = None
            while not stop_poll.is_set():
                main_state = job_state(jid)
                late_state = job_state(late_jid)
                pair = (main_state, late_state)
                if pair != last:
                    last = pair
                    state_timeline.append({"at": _now(), "main": main_state, "late": late_state})
                time.sleep(0.25)

        poller = threading.Thread(target=_poll, daemon=True)
        poller.start()

        start_taskmanager()
        new_tm = wait_for(lambda tm_before=tm_before: sorted(set(tm_ids()) - set(tm_before)), 90)
        tm_after = tm_ids()
        mark("taskmanager_registered", index=fault_index, new_ids=new_tm or [], all_ids=tm_after)
        fault["new_taskmanager_ids"] = new_tm or []

        def both_recovered(cp_main_before=cp_main_before, cp_late_before=cp_late_before):
            if job_state(jid) != "RUNNING" or job_state(late_jid) != "RUNNING":
                return None
            cp_main = job_checkpoints(jid)
            cp_late = job_checkpoints(late_jid)
            main_ok = (cp_main.get("restored") or 0) > (cp_main_before.get("restored") or 0)
            late_ok = (cp_late.get("restored") or 0) > (cp_late_before.get("restored") or 0)
            if main_ok and late_ok:
                return cp_main, cp_late
            return None

        recovered = wait_for(both_recovered, 120)
        stop_poll.set()
        poller.join(timeout=3)
        fault["state_timeline"] = state_timeline
        fault["job_states_observed"] = [row["main"] for row in state_timeline]
        fault["late_job_states_observed"] = [row["late"] for row in state_timeline]
        mark("job_state_transitions", index=fault_index,
             main=[row["main"] for row in state_timeline],
             late=[row["late"] for row in state_timeline])
        cp_main_after = job_checkpoints(jid)
        cp_late_after = job_checkpoints(late_jid)
        time.sleep(12)
        cp_main_later = job_checkpoints(jid)
        cp_late_later = job_checkpoints(late_jid)
        fault.update({
            "taskmanager_ids_after": tm_after,
            "checkpoints_main_after": cp_main_later,
            "checkpoints_late_after": cp_late_later,
            "main_restored_delta": (cp_main_after.get("restored") or 0) - (cp_main_before.get("restored") or 0),
            "late_restored_delta": (cp_late_after.get("restored") or 0) - (cp_late_before.get("restored") or 0),
            "recovered": bool(recovered and (cp_main_later.get("restored") or 0) > (cp_main_before.get("restored") or 0)),
            "recovered_at": _now(),
        })
        faults.append(fault)
        mark("fault_recovered", index=fault_index, recovered=fault["recovered"],
             main_restored_delta=fault["main_restored_delta"], late_restored_delta=fault["late_restored_delta"],
             checkpoints_main=cp_main_later, checkpoints_late=cp_late_later)
        if not fault["recovered"]:
            break

    faults_recovered = sum(1 for f in faults if f["recovered"])
    all_faults_recovered = faults_recovered == args.faults and len(faults) == args.faults

    # 恢复后写入第二批正常事件与第三批（含迟到事件）
    wave2 = generate(args.wave2_events, args.wave2_videos, args.wave2_minutes, args.wave2_seed, args.wave2_start)
    produce(wave2, "meta_lens_events")
    mark("wave2_produced", events=len(wave2), start=args.wave2_start, minutes=args.wave2_minutes)

    wave3 = generate(args.wave3_events, args.wave3_videos, args.wave3_minutes, args.wave3_seed, args.wave3_start,
                     late_events=args.late_events, late_seed=args.late_seed)
    normal_count = args.wave3_events + 1  # 含水位哨兵
    wave3_normal = wave3[:normal_count]
    wave3_late = wave3[normal_count:]
    produce(wave3_normal, "meta_lens_events")
    mark("wave3_normal_produced", events=len(wave3_normal), start=args.wave3_start, minutes=args.wave3_minutes)
    # 关键时序：哨兵与迟到事件之间必须留出间隔，让 Flink 周期性 watermark（默认 200ms 发射一次）
    # 先推进到 02:05:05 并关闭窗口。否则迟到事件会在水位发射前被窗口算子先看到，
    # 被当作准时事件计入（实测连续写入时 500 条中有 297 条被主作业计入）。
    time.sleep(args.late_delay)
    produce(wave3_late, "meta_lens_events")
    mark("wave3_late_produced", events=len(wave3_late), late_seed=args.late_seed, delay_seconds=args.late_delay)

    expected_closed_min = (before_summary["closed_windows"]
                           + args.wave2_videos * args.wave2_minutes
                           + args.wave3_videos * args.wave3_minutes)

    def after_visible():
        snap = collect()
        cons = snap.get("consistency", {})
        return snap if (
            cons.get("closed_windows", 0) >= expected_closed_min
            and cons.get("paimon_rows", 0) >= cons.get("closed_windows", 0)
            and cons.get("late_expected", 0) >= args.late_events
            and cons.get("late_side_output", 0) >= args.late_events
            and cons.get("late_ok")
        ) else None

    after_snap = None
    for _ in range(5):
        time.sleep(15)
        after_snap = after_visible()
        if after_snap is not None:
            break
    if after_snap is None:
        after_snap = collect()
    after_summary = summarize(after_snap)
    mark("after_recovery", **after_summary)

    final_tm_ids = tm_ids()
    restored_all = all_faults_recovered and after_summary["checkpoints_restored"] > before_summary["checkpoints_restored"]
    result = {
        "generated_at": _now(),
        "job_id": jid,
        "late_job_id": late_jid,
        "fault_count": args.faults,
        "faults_recovered": faults_recovered,
        "faults": faults,
        "taskmanager_pids": initial_tm_pids,
        "taskmanager_ids_before": initial_tm_ids,
        "taskmanager_ids_after": final_tm_ids,
        "timeline": timeline,
        "before": before_summary,
        "after": after_summary,
        "recovery": {
            "taskmanager_killed": True,
            "faults_injected": len(faults),
            "faults_recovered": faults_recovered,
            "new_taskmanager_registered": bool(faults) and all(f.get("new_taskmanager_ids") for f in faults),
            "restored_from_checkpoint": bool(restored_all),
            "checkpoints_before": faults[0]["checkpoints_main_before"] if faults else {},
            "checkpoints_after": faults[-1]["checkpoints_main_after"] if faults else {},
        },
        "wave2": {
            "events": len(wave2),
            "start": args.wave2_start,
            "minutes": args.wave2_minutes,
            "videos": args.wave2_videos,
        },
        "wave3": {
            "events": len(wave3),
            "normal_events": args.wave3_events + 1,
            "late_events": args.late_events,
            "start": args.wave3_start,
            "minutes": args.wave3_minutes,
            "videos": args.wave3_videos,
        },
        "late": {
            "expected": after_summary["late_expected"],
            "side_output": after_summary["late_side_output"],
            "mismatch_count": after_summary["late_mismatch_count"],
            "ok": after_summary["late_ok"],
        },
        "ok": bool(
            all_faults_recovered
            and after_summary["job_state"] == "RUNNING"
            and after_summary["late_job_state"] == "RUNNING"
            and after_summary["consistency_ok"]
            and after_summary["mismatch_count"] == 0
            and after_summary["late_ok"]
            and after_summary["late_expected"] == args.late_events
            and after_summary["late_side_output"] == args.late_events
            and after_summary["paimon_rows"] >= after_summary["closed_windows"]
        ),
    }
    out_path = Path(args.out)
    if not out_path.is_absolute():
        out_path = ROOT / out_path
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(json.dumps({
        "out": str(out_path),
        "job_id": jid,
        "late_job_id": late_jid,
        "faults": f"{faults_recovered}/{args.faults}",
        "after": after_summary,
        "ok": result["ok"],
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
