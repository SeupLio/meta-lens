# 运行版本与兼容性

> 本项目是单机、无 root 环境。以下区分“已实测组件”和“仅解压/预留、未完成端到端验收的组件”。

## 1. 已实测核心组合

| 组件 | 版本 | 证据 / 说明 |
|---|---|---|
| JDK | 17 | Spark 批处理实际运行环境 |
| Apache Spark | 3.5.10 | PySpark 批处理 ODS→DWD→DWS |
| Apache Iceberg | 1.7.1 | Spark Catalog 表实际写入、查询 |
| Iceberg Spark runtime | `iceberg-spark-runtime-3.5_2.12-1.7.1.jar` | 与 Spark 3.5 / Scala 2.12 匹配 |
| Python | 3.12（服务器 `.venv`） | pytest、DuckDB、语义层、分析模块 |
| DuckDB | 2.0.1（服务器 `.venv`） | Parquet 服务层与 SQL 执行；TPC-H SF1 22/22 答案一致 |
| sqlglot / pandas / numpy / statsmodels | 以 `pyproject.toml` 与服务器环境为准 | 语义层、血缘、因果与异常检测 |
| Apache Kafka | 3.9.1 / Scala 2.13 | KRaft 单节点，主题 `meta_lens_events`，端口 9092 |
| Apache Flink | 1.20.6 | standalone 集群，JobManager 8081；流式作业 `insert-into_paimon.meta_lens.dws_video_stream_minute` RUNNING |
| Apache Paimon | 0.9.0 | `paimon-flink-1.20-0.9.0.jar`；`data/paimon` 下主键表 + 快照落盘，DuckDB 直读 parquet 验证 |

官方兼容性参考：

- Iceberg Multi-Engine Support：<https://iceberg.apache.org/multi-engine-support/>。Spark 3.5 应使用 `iceberg-spark-runtime-3.5_2.12` 或 `_2.13`，且不要额外打包 `iceberg-core`、`iceberg-parquet` 等模块造成依赖冲突。
- Apache Spark 3.5 发布页：<https://spark.apache.org/releases/spark-release-3-5-5.html>。

## 2. 流式湖仓生态（已跑通，单机验证）

证据：`runs/lakehouse_ecosystem.json`、`runs/fault_recovery.json`（由 `scripts/verify_lakehouse.py`、`scripts/fault_recovery.py` 在服务器采集）。

- 链路：Kafka（KRaft，单分区 `meta_lens_events`）→ Flink SQL（UTC 1 分钟滚动窗口聚合，`stream/flink_kafka_to_paimon.sql`）→ Paimon 主键表 `meta_lens.dws_video_stream_minute`（按 `dt` 分区，主键 `(dt, window_start, video_id)`）。
- 流批对账：确定性回放 70,503 条事件（40 个视频 × 35 个窗口 + 3 条水位哨兵 + 500 条迟到事件），批处理侧从 Kafka 原始事件按到达顺序重算，与 Paimon 落盘结果逐行比对：1,400 个已关闭窗口 / 1,400 行全部一致，0 条不一致。
- 迟到侧输出：独立 Flink 作业 `stream/LateEventSideOutputJob.java` 用 `sideOutputLateData` 捕获哨兵之后的 500 条过期事件，写入 `data/stream/late_events.jsonl`，与批处理模拟逐条一致（500/500）。
- 故障恢复：连续 3 次 `kill -9` TaskManager，每次新实例注册，主作业与迟到作业均从 checkpoint 恢复（`restored` 各 +1），恢复后第二、三批事件仍正常聚合且对账 0 不一致。
- 启动：`source infra/env.sh && bash stream/start_lakehouse.sh`（需 `taskmanager.numberOfTaskSlots: 2`，再 `bash stream/start_late_detector.sh`）；回放：`python stream/replay_events.py --produce ...`；验证：`.venv/bin/python scripts/verify_lakehouse.py`；故障实验：`.venv/bin/python scripts/fault_recovery.py --faults 3`。

## 2.1 TPC-H SF1（公开基准）

证据：`runs/tpch_duckdb.json`（`python -m bench.tpch_duckdb --sf 1`）。

- DuckDB 2.0.1 内置 `tpch` 扩展现场生成 SF1 数据：lineitem 6,001,215 行。
- 22 条查询全部执行成功，结果与 `tpch_answers(1.0)` 参考答案逐单元格一致（22/22）。
- 22 查询总耗时 6.41s，中位 222ms，最大 1,008ms（服务器单机 256 vCPU，内存内执行，不含数据生成）。

## 2.2 真实 LLM Agent 与 BFCL v4 工具调用

- 模型接入：OpenAI 兼容 `/chat/completions`（模型 `step-5`），配置只从环境变量 `ML_LLM_BASE_URL` / `ML_LLM_API_KEY` / `ML_LLM_MODEL` 读取；代码见 `agent/llm_client.py`。
- Agent：`agent/llm_agent.py` 通过 `list_metrics` / `describe_metric` / `query_metrics` 三个语义层工具完成规划、错误恢复与数字引用校验；演示证据 `runs/llm_agent_demo.json`（5 步，`verified=true`）。
- 基准：BFCL v4 官方题目与 possible_answer（`bench/data/bfcl/`），判分使用官方 `bfcl-eval 2026.3.23` AST checker；每类前 50 题共 200 题，170/200 = 85.0%（simple_python 84%、multiple 86%、parallel 82%、irrelevance 88%），证据 `runs/bfcl_eval.json`。
- 边界：本地固定切片复现，不是官方 leaderboard 提交；DABstep / Spider 2.0 / BIRD 端到端榜单未跑。

## 2.3 GPU 训练环境与结果

- 硬件：3 × NVIDIA A100-SXM4-80GB（CUDA 驱动接口可用；`nvidia-smi` 需 `LD_LIBRARY_PATH` 指向 `gameemo/nvml/lib` 下匹配内核模块 580.178.04 的 `libnvidia-ml.so`）。
- 软件：torch 2.14.0+cu130、transformers 5.22.2、peft 0.22.0、accelerate 1.16.0、duckdb 2.0.1；基座模型 Qwen3-8B（bf16，`enable_thinking=False`），LoRA r=16/α=32。
- BFCL v4 工具调用（官方 ast_checker）：基座 184/200（92.0%）→ SFT 185/200（92.5%）→ SFT+GRPO 186/200（93.0%）；训练数据 ToolACE + When2Call（8-gram 去污染，不含 BFCL）。证据 `runs/bfcl_qwen3_8b_{base,sft_v2,grpo}.json`。
- NL→MetricQL 执行反馈（项目内自建评测）：基座 68/207（32.85%）→ SFT 198/207（95.65%）；GRPO 12 步无额外变化（奖励饱和）。证据 `runs/nl2mql_eval_qwen3_8b_{base,sft,grpo}.json`。
- 报告：`docs/training_report.md`；训练元数据 `runs/training/`；数据构建 `training/toolcall/data.py`、`training/nl2mql/dataset.py`。

## 3. 已解压或配置，但未完成全套验收

| 组件 | 版本 | 当前边界 |
|---|---|---|
| Flink Nexmark | 1.20.6 | `bench/nexmark.py` 仅提供真实 jar 编排入口；无 Nexmark 吞吐、p99、故障恢复实测 |
| StarRocks | 未部署 | 服务层使用 DuckDB + Parquet 替代 |
| Airflow / Marquez / Superset | 未部署 | 不能列为已实现 |

## 4. 环境决策

- 服务器无 root、无 Docker，因此不把 docker-compose 写成可运行交付。
- `/mnt/data_disk` inode 已耗尽，所有工作目录与临时文件使用 `/mnt/data_disk_2/lipeishuo`。
- Spark 使用本地模式；视频 DWD 的 760 万行维表广播曾触发 JVM 崩溃，改为排序合并连接，并在相关作业关闭 whole-stage codegen。
- Flink 使用 `parent-first` classloader，否则 Paimon 读不到 `$FLINK_HOME/lib` 里的 Hadoop 客户端类（`NoClassDefFoundError: org/apache/hadoop/conf/Configuration`）。
- Flink 集群、Kafka、平台服务均用 `setsid nohup` 启动，避免 SSH 会话结束时被 SIGHUP 杀掉。
- 这些设置是当前环境的实测规避方案，不代表 Spark 3.5.10 + Iceberg 1.7.1 的通用最优配置。
