#!/usr/bin/env bash
# Meta-Lens 湖仓生态：Kafka -> Flink SQL -> Paimon 流式管道
# 用法：
#   source infra/env.sh && bash stream/start_lakehouse.sh [bootstrap]
# 说明：
#   - 单机无 root 环境，Kafka 使用 KRaft 模式，数据目录在 data/stream/kafka-logs
#   - Flink standalone 集群 JobManager 监听 8081
#   - Paimon warehouse 在 data/paimon
#   - 所有临时目录使用 ML_TMP（数据盘），不写根分区
set -euo pipefail
cd "$(dirname "$0")/.."
source infra/env.sh

KAFKA_CFG="$ML_ROOT/data/stream/server.properties"
KAFKA_LOG="$ML_ROOT/data/stream/kafka-logs"
TOPIC="meta_lens_events"
PAIMON_WH="$ML_ROOT/data/paimon"
FLINK_JOB_SQL="$ML_ROOT/stream/flink_kafka_to_paimon.sql"

mkdir -p "$KAFKA_LOG" "$PAIMON_WH" "$ML_ROOT/data/stream"

# ---------- 1. Kafka (KRaft) ----------
if ! ss -ltn 2>/dev/null | grep -q ':9092 '; then
  if [ ! -f "$KAFKA_CFG" ]; then
    sed -e "s|^log.dirs=.*|log.dirs=$KAFKA_LOG|" \
        "$KAFKA_HOME/config/kraft/server.properties" > "$KAFKA_CFG"
  fi
  if [ ! -f "$KAFKA_LOG/meta.properties" ]; then
    CID="$($KAFKA_HOME/bin/kafka-storage.sh random-uuid 2>/dev/null | tail -1)"
    "$KAFKA_HOME/bin/kafka-storage.sh" format -t "$CID" -c "$KAFKA_CFG" --ignore-formatted >/dev/null 2>&1
  fi
  setsid nohup "$KAFKA_HOME/bin/kafka-server-start.sh" "$KAFKA_CFG" \
      > "$ML_ROOT/data/stream/kafka.log" 2>&1 < /dev/null &
  for i in $(seq 1 30); do
    ss -ltn 2>/dev/null | grep -q ':9092 ' && break
    sleep 1
  done
fi
ss -ltn 2>/dev/null | grep -q ':9092 ' || { echo "Kafka 未监听 9092" >&2; exit 1; }

# 创建主题（幂等）。单分区：单机场景下保证 watermark 全局推进，窗口关闭时机可预期。
"$KAFKA_HOME/bin/kafka-topics.sh" --bootstrap-server 127.0.0.1:9092 \
  --create --if-not-exists --topic "$TOPIC" --partitions 1 --replication-factor 1 >/dev/null 2>&1 || true

# ---------- 2. Flink standalone ----------
if ! curl -s -m 3 http://127.0.0.1:8081/overview >/dev/null 2>&1; then
  setsid nohup "$FLINK_HOME/bin/start-cluster.sh" > "$ML_ROOT/data/stream/flink-start.log" 2>&1 < /dev/null &
  for i in $(seq 1 30); do
    curl -s -m 3 http://127.0.0.1:8081/overview >/dev/null 2>&1 && break
    sleep 1
  done
fi
curl -s -m 3 http://127.0.0.1:8081/overview >/dev/null 2>&1 || { echo "Flink 未监听 8081" >&2; exit 1; }

# 确保 connector jar 在 Flink lib
for jar in paimon-flink-1.20-0.9.0.jar flink-sql-connector-kafka-3.3.0-1.20.jar; do
  [ -f "$FLINK_HOME/lib/$jar" ] || cp "$ML_JARS/$jar" "$FLINK_HOME/lib/"
done

# ---------- 3. 提交 Flink SQL 作业 ----------
echo "[lakehouse] Kafka + Flink 就绪，提交流式管道..."
"$FLINK_HOME/bin/sql-client.sh" -f "$FLINK_JOB_SQL" 2>&1 | tail -20

echo "[lakehouse] 主作业已提交。检查 Paimon 表："
ls -R "$PAIMON_WH" | head -20

# 迟到侧输出作业需要 Flink 集群至少有 2 个 slot（主作业 1 个 + 侧输出作业 1 个）：
# 在 flink conf/config.yaml 设置 taskmanager.numberOfTaskSlots: 2 并重启集群后执行：
#   bash stream/start_late_detector.sh
echo "[lakehouse] 迟到侧输出：设置 taskmanager.numberOfTaskSlots=2 后运行 bash stream/start_late_detector.sh"
