#!/usr/bin/env bash
# 编译并提交 Flink 迟到事件侧输出作业（需要 Flink 集群至少有 2 个 slot：
# 主 SQL 聚合作业占 1 个，本作业占 1 个；在 flink-conf/config.yaml 设置
# taskmanager.numberOfTaskSlots: 2 并重启集群）。
set -euo pipefail
cd "$(dirname "$0")/.."
source infra/env.sh

LATE_OUT="$ML_ROOT/data/stream/late_events.jsonl"
JAR="$ML_ROOT/build/late-event-side-output.jar"
CLASSES="$ML_ROOT/build/late_classes"
SRC="$ML_ROOT/stream/LateEventSideOutputJob.java"

mkdir -p "$ML_ROOT/build" "$ML_ROOT/data/stream"
if [ ! -f "$JAR" ] || [ "$SRC" -nt "$JAR" ]; then
  echo "[late] compiling $SRC ..."
  rm -rf "$CLASSES" && mkdir -p "$CLASSES"
  "$JAVA_HOME/bin/javac" -cp "$FLINK_HOME/lib/*" -d "$CLASSES" "$SRC"
  "$JAVA_HOME/bin/jar" cfe "$JAR" LateEventSideOutputJob -C "$CLASSES" .
fi

job_running() {
  curl -s -m 3 http://127.0.0.1:8081/jobs/overview | python3 -c "
import sys, json
jobs = json.load(sys.stdin).get('jobs', [])
sys.exit(0 if any('meta-lens-late-side-output' in j.get('name', '') and j.get('state') == 'RUNNING' for j in jobs) else 1)
" 2>/dev/null
}

if job_running; then
  echo "[late] job already running; skip"
  exit 0
fi

: > "$LATE_OUT"
setsid nohup "$FLINK_HOME/bin/flink" run -d -c LateEventSideOutputJob "$JAR" \
  --bootstrap 127.0.0.1:9092 --topic meta_lens_events --out "$LATE_OUT" \
  > "$ML_ROOT/data/stream/late-submit.log" 2>&1 < /dev/null &
for i in $(seq 1 20); do
  sleep 1
  if job_running; then
    echo "[late] submitted"
    exit 0
  fi
done
echo "[late] submit failed; see data/stream/late-submit.log" >&2
tail -20 "$ML_ROOT/data/stream/late-submit.log" >&2 || true
exit 1
