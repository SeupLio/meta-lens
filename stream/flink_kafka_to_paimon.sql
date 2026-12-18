-- Meta-Lens 湖仓生态：Kafka -> Flink SQL -> Paimon
-- 运行：flink sql-client.sh -f stream/flink_kafka_to_paimon.sql
-- 说明：作业持续消费 Kafka 主题 meta_lens_events，按事件时间做 1 分钟滚动聚合，
--       结果写入 Paimon 主键表（主键 = 天分区 + 分钟窗口 + video_id，支持更新与去重）。
--       时间语义固定为 UTC，保证流批两侧窗口对齐。

SET 'execution.runtime-mode' = 'streaming';
SET 'execution.checkpointing.interval' = '10s';
SET 'table.exec.source.idle-timeout' = '30s';
SET 'table.local-time-zone' = 'UTC';
-- 故障恢复：TaskManager 被杀后自动从最近一次 checkpoint 重启
SET 'restart-strategy.type' = 'fixed-delay';
SET 'restart-strategy.fixed-delay.attempts' = '100';
SET 'restart-strategy.fixed-delay.delay' = '2s';

-- Paimon Catalog（文件系统 warehouse，单机无外部 metastore）
CREATE CATALOG paimon WITH (
  'type' = 'paimon',
  'warehouse' = 'file:///mnt/data_disk_2/lipeishuo/meta-lens/data/paimon'
);

-- Kafka 源表：JSON 事件，事件时间为毫秒时间戳
CREATE TABLE IF NOT EXISTS default_catalog.default_database.kafka_events (
  video_id STRING,
  user_id STRING,
  tab INT,
  event_type STRING,
  event_time BIGINT,
  ts AS TO_TIMESTAMP_LTZ(event_time, 3),
  WATERMARK FOR ts AS ts - INTERVAL '5' SECOND
) WITH (
  'connector' = 'kafka',
  'topic' = 'meta_lens_events',
  'properties.bootstrap.servers' = '127.0.0.1:9092',
  'properties.group.id' = 'meta_lens_flink',
  'scan.startup.mode' = 'earliest-offset',
  'format' = 'json',
  'json.fail-on-missing-field' = 'false',
  'json.ignore-parse-errors' = 'true'
);

-- Paimon 结果表：按天分区，主键 (dt, window_start, video_id)
-- 注意：主键必须包含分钟窗口，否则同一天多个 1 分钟窗口会互相覆盖。
CREATE TABLE IF NOT EXISTS paimon.meta_lens.dws_video_stream_minute (
  dt STRING,
  window_start STRING,
  video_id STRING,
  impressions BIGINT,
  clicks BIGINT,
  long_views BIGINT,
  PRIMARY KEY (dt, window_start, video_id) NOT ENFORCED
) PARTITIONED BY (dt) WITH (
  'bucket' = '2'
);

-- 流式聚合：1 分钟滚动窗口，按视频统计曝光/点击/长播
INSERT INTO paimon.meta_lens.dws_video_stream_minute
SELECT
  DATE_FORMAT(TUMBLE_START(ts, INTERVAL '1' MINUTE), 'yyyy-MM-dd') AS dt,
  DATE_FORMAT(TUMBLE_START(ts, INTERVAL '1' MINUTE), 'yyyy-MM-dd HH:mm') AS window_start,
  video_id,
  SUM(CASE WHEN event_type = 'impression' THEN 1 ELSE 0 END) AS impressions,
  SUM(CASE WHEN event_type = 'click' THEN 1 ELSE 0 END) AS clicks,
  SUM(CASE WHEN event_type = 'long_view' THEN 1 ELSE 0 END) AS long_views
FROM default_catalog.default_database.kafka_events
WHERE video_id <> '__watermark__'
GROUP BY
  TUMBLE(ts, INTERVAL '1' MINUTE),
  video_id;
