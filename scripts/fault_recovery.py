"""Flink 故障恢复实验：杀死 TaskManager，验证作业从 checkpoint 恢复且不丢不重。

在服务器上运行（流式作业已 RUNNING、Kafka/Flink 在线）：

    .venv/bin/python scripts/fault_recovery.py --out runs/fault_recovery.json

流程：
1. 记录故障前的作业状态、checkpoint 与流批对账结果；
2. kill -9 TaskManager 进程，轮询作业状态与 checkpoint 计数；
3. 重启 TaskManager，等待新的 TaskManager 注册、作业恢复 RUNNING（restored checkpoint 增加）；
4. 再写入第二批事件（新时间范围），等待窗口关闭后重新对账；
5. 输出完整时间线与恢复前后对比证据。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import signal
import subprocess
import sys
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


def _get(path: str, timeout: int = 8):
    with urllib.request.urlopen(f"{FLINK}{path}", timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _now() -> str:
    return dt.datetime.now(dt.UTC).isoformat()


def find_job() -> dict | None:
    try:
        jobs = _get("/jobs/overview").get("jobs", [])
    except Exception:  # noqa: BLE001
        return None
    candidates = [
        j for j in jobs
        if JOB_KEY in j.get("name", "") and "insert-into" in j.get("name", "")
        and j.get("state") == "RUNNING"
    ] or [
        j for j in jobs
        if JOB_KEY in j.get("name", "") and "insert-into" in j.get("name", "")
    ]
    return candidates[0] if candidates else None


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
    cons = snapshot.get("consistency", {})
    res = snapshot.get("result", {})
    return {
        "job_state": job.get("state"),
        "checkpoints_completed": job.get("checkpoints_completed"),
        "checkpoints_failed": job.get("checkpoints_failed"),
        "checkpoints_restored": job.get("checkpoints_restored"),
        "kafka_events": cons.get("kafka_events"),
        "closed_windows": cons.get("closed_windows"),
        "paimon_rows": res.get("rows"),
        "mismatch_count": cons.get("mismatch_count"),
        "consistency_ok": cons.get("ok"),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="runs/fault_recovery.json")
    ap.add_argument("--wave2-events", type=int, default=10_000)
    ap.add_argument("--wave2-videos", type=int, default=40)
    ap.add_argument("--wave2-minutes", type=int, default=5)
    ap.add_argument("--wave2-seed", type=int, default=7)
    ap.add_argument("--wave2-start", default="2026-12-17T01:00:00Z")
    args = ap.parse_args()

    timeline: list[dict] = []

    def mark(event: str, **extra) -> None:
        timeline.append({"at": _now(), "event": event, **extra})

    job = find_job()
    if not job:
        raise SystemExit("未找到运行中的流式作业")
    jid = job["jid"]
    mark("job_located", jid=jid, state=job.get("state"))

    before = collect()
    before_summary = summarize(before)
    cp_before = job_checkpoints(jid)
    tm_before = tm_ids()
    mark("before_fault", **before_summary, taskmanager_ids=tm_before, checkpoints=cp_before)

    tm_pids = find_tm_pids()
    if not tm_pids:
        raise SystemExit("未找到 TaskManager 进程")
    mark("taskmanager_found", pids=tm_pids, ids=tm_before)

    for pid in tm_pids:
        try:
            os.kill(pid, signal.SIGKILL)
            mark("taskmanager_killed", pid=pid)
        except ProcessLookupError:
            mark("taskmanager_already_gone", pid=pid)

    # 轮询 12 秒，观察作业状态与 checkpoint 计数变化
    observed_states: list[str] = []
    cp_while_down = cp_before
    deadline = time.time() + 12
    while time.time() < deadline:
        state = job_state(jid)
        if state and (not observed_states or observed_states[-1] != state):
            observed_states.append(state)
            mark("job_state_observed", state=state)
        cp_while_down = job_checkpoints(jid) or cp_while_down
        time.sleep(0.5)
    mark("after_kill_poll", states=observed_states, checkpoints=cp_while_down,
         registered_taskmanagers=tm_ids())

    start_taskmanager()
    new_tm = wait_for(lambda: sorted(set(tm_ids()) - set(tm_before)), 90)
    tm_after = tm_ids()
    mark("taskmanager_registered", new_ids=new_tm or [], all_ids=tm_after)

    def job_recovered():
        if job_state(jid) != "RUNNING":
            return None
        cp = job_checkpoints(jid)
        if (cp.get("restored") or 0) > (cp_before.get("restored") or 0):
            return cp
        return None

    cp_after = wait_for(job_recovered, 120)
    mark("job_running_again", recovered=bool(cp_after), job_state=job_state(jid),
         checkpoints=cp_after or job_checkpoints(jid))
    if not cp_after:
        raise SystemExit("作业未在 120 秒内从 checkpoint 恢复")

    # 等 checkpoint 继续推进
    time.sleep(12)
    cp_later = job_checkpoints(jid)
    mark("checkpoints_after_recovery", first=cp_after, later=cp_later)

    # 第二批事件（新时间范围），验证恢复后仍持续处理且结果精确
    wave2 = generate(args.wave2_events, args.wave2_videos, args.wave2_minutes,
                     args.wave2_seed, args.wave2_start)
    produce(wave2, "meta_lens_events")
    mark("wave2_produced", events=len(wave2), start=args.wave2_start, minutes=args.wave2_minutes)

    def wave2_visible():
        snap = collect()
        cons = snap.get("consistency", {})
        expected_closed = cons.get("closed_windows", 0)
        # 第二批覆盖 5 分钟 * 40 视频 = 200 个窗口；等全部落盘
        return snap if expected_closed >= before_summary["closed_windows"] + 200 and cons.get("paimon_rows", 0) >= expected_closed else None

    after_snap = None
    for _ in range(5):
        time.sleep(10)
        after_snap = wave2_visible()
        if after_snap is not None:
            break
    if after_snap is None:
        after_snap = collect()
    after_summary = summarize(after_snap)
    mark("after_recovery", **after_summary)

    restored_delta = (cp_later.get("restored") or 0) > (cp_before.get("restored") or 0)
    new_tm_registered = bool(new_tm)
    recovered_cp = bool(restored_delta and new_tm_registered)
    result = {
        "generated_at": _now(),
        "job_id": jid,
        "taskmanager_pids": tm_pids,
        "taskmanager_ids_before": tm_before,
        "taskmanager_ids_after": tm_after,
        "timeline": timeline,
        "before": before_summary,
        "after": after_summary,
        "recovery": {
            "taskmanager_killed": True,
            "job_states_observed_while_down": observed_states,
            "checkpoints_while_down": cp_while_down,
            "new_taskmanager_registered": new_tm_registered,
            "restored_from_checkpoint": restored_delta,
            "checkpoints_before": cp_before,
            "checkpoints_after": cp_later,
        },
        "wave2": {
            "events": len(wave2),
            "start": args.wave2_start,
            "minutes": args.wave2_minutes,
            "videos": args.wave2_videos,
        },
        "ok": bool(
            after_summary["job_state"] == "RUNNING"
            and after_summary["consistency_ok"]
            and after_summary["mismatch_count"] == 0
            and recovered_cp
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
        "states_while_down": observed_states,
        "new_taskmanager": new_tm,
        "restored_from_checkpoint": restored_delta,
        "after": after_summary,
        "ok": result["ok"],
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
