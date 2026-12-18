"""确定性事件回放器：生成视频行为事件并写入 Kafka 主题。

用于流批对账与故障恢复实验：同样的种子与参数总是生成完全相同的事件序列。

用法：
    python stream/replay_events.py --events 50000 --videos 40 --minutes 25 \
        --seed 42 --out data/stream/events.jsonl
    python stream/replay_events.py --events 10000 --videos 40 --minutes 25 \
        --seed 7 --produce --topic meta_lens_events
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import random
import subprocess
from pathlib import Path

DEFAULT_START = "2026-12-17T00:00:00Z"
DEFAULT_TOPIC = "meta_lens_events"
EVENT_WEIGHTS = [("impression", 70), ("click", 20), ("long_view", 10)]


def _kafka_home() -> str:
    home = os.environ.get("KAFKA_HOME", "")
    if home:
        return home
    default = Path("/mnt/data_disk_2/lipeishuo/tools/kafka_2.13-3.9.1")
    return str(default) if default.exists() else ""


def generate(events: int, videos: int, minutes: int, seed: int, start: str) -> list[dict]:
    if events < videos * minutes:
        raise ValueError("events 必须不少于 videos * minutes，以保证每个视频每分钟至少一条")
    base = dt.datetime.fromisoformat(start.replace("Z", "+00:00"))
    base_ms = int(base.timestamp() * 1000)
    rng = random.Random(seed)
    types: list[str] = []
    for name, weight in EVENT_WEIGHTS:
        types.extend([name] * weight)
    rows: list[dict] = []

    def add(video_id: str, user_id: str, event_type: str, event_ms: int) -> None:
        rows.append({
            "video_id": video_id,
            "user_id": user_id,
            "tab": rng.randrange(3),
            "event_type": event_type,
            "event_time": event_ms,
        })

    # 基线：每个视频每分钟至少一条曝光，保证窗口覆盖完整
    for minute in range(minutes):
        for v in range(videos):
            add(f"v{v + 1:03d}", f"u{rng.randrange(1, 5001):04d}", "impression",
                base_ms + minute * 60_000 + rng.randrange(0, 60_000))
    # 其余事件随机分布
    for _ in range(events - videos * minutes):
        minute = rng.randrange(minutes)
        add(f"v{rng.randrange(1, videos + 1):03d}", f"u{rng.randrange(1, 5001):04d}",
            rng.choice(types), base_ms + minute * 60_000 + rng.randrange(0, 60_000))
    rows.sort(key=lambda r: (r["event_time"], r["video_id"], r["event_type"]))

    # 水位推进哨兵：事件时间 = 最后一个真实窗口结束后 10 秒。
    # 它让 watermark 越过所有真实窗口的结束时间，触发窗口落盘；
    # 它自己所在的窗口尚未关闭，会在对账中记为 pending。
    sentinel_ms = base_ms + minutes * 60_000 + 10_000
    rows.append({
        "video_id": "__watermark__",
        "user_id": "system",
        "tab": 0,
        "event_type": "heartbeat",
        "event_time": sentinel_ms,
    })
    return rows


def produce(rows: list[dict], topic: str) -> None:
    kafka_home = _kafka_home()
    if not kafka_home:
        raise RuntimeError("找不到 KAFKA_HOME，无法写入 Kafka")
    env = os.environ.copy()
    java_bin = Path("/mnt/data_disk_2/lipeishuo/tools/jdk-17/bin")
    if java_bin.exists():
        env["PATH"] = f"{java_bin}:{env.get('PATH', '')}"
    payload = "".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n" for r in rows)
    proc = subprocess.run(
        [f"{kafka_home}/bin/kafka-console-producer.sh", "--bootstrap-server", "127.0.0.1:9092", "--topic", topic],
        input=payload, capture_output=True, text=True, timeout=300, env=env,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"kafka-console-producer 失败: {proc.stderr[-500:]}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--events", type=int, default=50_000)
    ap.add_argument("--videos", type=int, default=40)
    ap.add_argument("--minutes", type=int, default=25)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--start", default=DEFAULT_START)
    ap.add_argument("--out", default="")
    ap.add_argument("--produce", action="store_true")
    ap.add_argument("--topic", default=DEFAULT_TOPIC)
    args = ap.parse_args()

    rows = generate(args.events, args.videos, args.minutes, args.seed, args.start)
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with out_path.open("w", encoding="utf-8") as fh:
            for r in rows:
                fh.write(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n")
    if args.produce:
        produce(rows, args.topic)
    print(json.dumps({
        "events": len(rows),
        "videos": args.videos,
        "minutes": args.minutes,
        "seed": args.seed,
        "start": args.start,
        "sentinel_time": rows[-1]["event_time"],
        "produced": bool(args.produce),
        "out": args.out or None,
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
