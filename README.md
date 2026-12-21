# Meta-Lens

![CI](https://github.com/SeupLio/meta-lens/actions/workflows/ci.yml/badge.svg)

Meta-Lens 是一个以**指标语义层**为主线的湖仓工程：核心解决“同一指标口径漂移、JOIN 扇出、坏数据静默进入下游、报告数字无法追溯”这四个数仓信任问题；批处理湖仓、流式生态、Join 性能实验、真实 LLM Agent、血缘与演示平台都围绕这条主线做扩展验证，而不是并列卖点。

项目强调**证据优先**：每个结论都对应 `runs/` 或 `outputs/evidence/` 下的落盘 JSON/日志与可复现命令；没有跑过的评测在 `bench/registry.yaml` 里明确标为 `planned` / `adapter_ready` / `requires_api`，不会写进结论。

## 主线与扩展

**主线（唯一突出亮点）：指标语义层与可核对指标证据链。** 它回答的是“这个指标到底怎么算、为什么不会算错、每个数字能不能回指到查询结果”：

1. **统一指标定义**：Dota 2 / KuaiRand 双域 72 个指标（game 38 / video 34），一个指标只有一处权威定义（`semantic/models/`）。
2. **编译期防错**：MetricQL → SQL 编译器先按各自模型聚合再连接（防扇出）、比率分子分母分别聚合、不可达过滤/时间直接拒绝编译、`count_distinct` 粒度保护；每条查询带 `query_id` 账本（`semantic/compiler.py`、`semantic/executor.py`）。
3. **质量与对账**：5 类可执行质量契约对坏数据 5/5 阻断；DWD 明细、DWS 宽表、服务层预聚合表三路径对账 5/5 差值 0。
4. **外部校验**：真实 MetricFlow 0.214.0 Engine 在固定双域样本上 107/107 SQL 一致、0 错误；35 项语义蜕变检查通过、929 条编译执行。

**扩展（围绕主线的验证，不作为并列卖点）**：

| 扩展 | 它为主线验证什么 | 关键证据 |
|---|---|---|
| Spark + Iceberg 批处理底座 | 给语义层提供真实分层数据（ODS→DWD→DWS→DuckDB 服务层） | 253 万行 Dota 对局、324 万行 KuaiRand 曝光；14 张表导出 |
| Spark Join 性能实验 | 验证批处理底座的倾斜优化取舍 | 5 策略 × 3 轮；广播小表 13.63 s（默认 14.98 s，-9.0%）；输出行数与校验和一致 |
| Kafka → Flink → Paimon 流式湖仓 | 验证同一窗口口径下的流批对账、迟到侧输出与多次故障恢复 | 70,503 条事件、1,400 个 1 分钟窗口、0 不一致；500 条迟到事件侧输出 500/500 一致；3 次强杀 TaskManager 全部从 checkpoint 恢复 |
| 真实 LLM 工具调用 Agent | 验证语义层可被模型安全调用：工具白名单、错误恢复、数字引用校验 | BFCL v4 200 题 170/200（85.0%）；Agent 演示 5 步 `verified=true` |
| 血缘 / 因果 / 演示平台 | 支撑指标变更影响分析、专项分析与可视化交付 | 5 个血缘扰动案例；可运行交互演示平台 |

**一句话版本**：主线是把指标口径做成“可定义、可编译、可阻断、可对账、可追溯”的语义层；流式、性能实验、LLM Agent 等都是在这条主线上做的扩展验证。

```text
OpenDota Explorer / heroStats        KuaiRand parquet
                |                            |
                v                            v
        ODS 原始明细                  ODS 原始明细
                |                            |
                +------------+---------------+
                             v
                 DWD 明细 + 维表 + 隔离区
                             |
              +--------------+--------------+
              |                             |
       DWS 游戏宽表                  DWS 视频宽表
       hero/player/region              video/user/tag
              |                             |
              +------------+---------------+
                           v
              Parquet 导出（14 张表）
                           |
                           v
          DuckDB serving.duckdb（只读服务层）
              |              |               |
       MetricQL 编译器   一致性对账      指标卡 / 展示站
              |
       SQL 执行 + query_id 账本
              |
       白名单工具 -> 报告 -> 数字引用校验

流式旁路：Kafka（KRaft）-> Flink SQL 1 分钟窗口 -> Paimon 主键表
          确定性回放 -> 批处理侧重算 -> 逐窗口对账 / 故障恢复验证

旁路：sqlglot 列级血缘 -> 影响分析
      DuckDB 执行级扰动 -> 血缘真值 / run card
      数据契约 -> 坏数据阻断
```

## 已实测结果

数据时间：2026-12-13 至 2026-12-18。下表均为服务器实测值，证据路径相对仓库根目录。

| 项目 | 实测结果 | 证据 |
|---|---:|---|
| Dota 2 玩家对局 | 2,536,810 行 / 253,681 场 | `outputs/Meta-Lens-showcase-data.json` |
| KuaiRand 视频曝光 | 3,235,996 行（2022-04-08 至 2022-05-08） | 同上 |
| 服务层导出 | 14 张 Parquet 表 + DuckDB 只读服务层 | `jobs/spark/export_serving.py`、`serve/duckdb/build.py` |
| 三路径对账 | 5 项指标差值均为 0 | `outputs/evidence/reports/consistency_*.json` |
| 质量契约坏数据注入 | 5/5 阻断（行数骤降、主键重复、空值激增、越界、分布漂移） | `outputs/evidence/reports/quality_injection.json` |
| 指标卡 | 72 张（game 38 / video 34），不完整卡 0 | `metric_platform/build.py` |
| 语义蜕变检查 / 编译执行 | 35 项通过；929 条编译执行 | `outputs/Meta-Lens-showcase-data.json` |
| 血缘执行级扰动 | 5 个案例；合并 P=0.467、R=0.280、F1=0.350 | `outputs/evidence/runs/lineage_perturbation/latest.json` |
| MetricFlow 真实 SQL 差分 | 107/107 一致，0 错误（固定双域样本） | `runs/metricflow_diff/latest.json` |
| Spark Join 性能实验 | 5 策略 × 3 轮；广播小表中位 13.63 s（默认 14.98 s，-9.0%）；AQE -6.3%；五策略输出行数与校验和一致 | `runs/skew_experiment/latest.json`、`raw/` |
| 流式湖仓对账 | Kafka → Flink → Paimon：70,503 条事件、1,400 个 1 分钟窗口、1,400 行，0 不一致；500 条迟到事件侧输出 500/500 一致 | `runs/lakehouse_ecosystem.json` |
| 流式故障恢复 | 连续 3 次 `kill -9` TaskManager，每次新实例注册、主作业与迟到作业均从 checkpoint 恢复（restored 各 +1），恢复后仍对账 0 不一致 | `runs/fault_recovery.json` |
| TPC-H SF1 公开基准 | DuckDB 2.0.1 内存执行：lineitem 6,001,215 行，22/22 查询与参考答案一致，总耗时 6.41 s（中位 222 ms） | `runs/tpch_duckdb.json` |
| BFCL v4 工具调用公开基准（API） | **170/200 = 85.0%**（simple_python 84% · multiple 86% · parallel 82% · irrelevance 88%）；官方 `bfcl-eval 2026.3.23` AST checker 判分 | `runs/bfcl_eval.json` |
| BFCL v4 工具调用（本地 Qwen3-8B，SFT+GRPO） | 基座 **184/200 = 92.0%** → LoRA SFT **185/200 = 92.5%** → SFT+GRPO **186/200 = 93.0%**（simple_python 96% · multiple 94% · parallel 90% · irrelevance 92%）；官方 ast_checker 判分；训练数据 ToolACE/When2Call 8-gram 去污染 | `runs/bfcl_qwen3_8b_base.json`、`runs/bfcl_qwen3_8b_sft_v2.json`、`runs/bfcl_qwen3_8b_grpo.json` |
| NL→MetricQL 执行反馈训练（项目内） | Qwen3-8B LoRA SFT：**32.85% → 95.65%**（68/207 → 198/207），GRPO 12 步无额外变化（奖励饱和）；自建模板 + 留出指标，仅作过程证据 | `runs/nl2mql_eval_qwen3_8b_base.json`、`runs/nl2mql_eval_qwen3_8b_sft.json`、`runs/nl2mql_eval_qwen3_8b_grpo.json` |
| 真实 LLM 工具调用 Agent | 模型自行规划工具调用与错误恢复，5 步完成 CTR 查询，数字引用校验 `verified=true` | `runs/llm_agent_demo.json` |
| 自动化测试 | 158 passed；P0 变异敏感性 6/6 | `runs/pytest-final.txt`、`runs/p0_mutation.json` |
| 交互演示平台 | 真实执行 MetricQL、质量契约、对账、性能实验、流式湖仓与受控工作流 | `serve/platform/`、`outputs/platform-*.png` |

> 三路径指 DWD 明细聚合、DWS 宽表、服务层预聚合表；不是 Spark/Flink/StarRocks 三套引擎对账。  
> 展示站快照与证据日志归档在 `outputs/`；原始 8 GB 数据与生产服务层留在原服务器，不随仓库分发。仓库内的 `data/sample/lake.duckdb` 是可离线运行的归档样本，用于测试与平台演示。

## 快速开始

要求 Python 3.11+。以下命令不需要 GPU、Docker、root 或外部数据。

```bash
python -m venv .venv
source .venv/bin/activate            # Windows Git Bash: source .venv/Scripts/activate
python -m pip install -e ".[dev]"

python -m pytest                     # 144 passed（node 可用时额外校验页面 JS 语法）
python -m quality.demo_injection     # 5 类坏数据均应 blocked
```

### 运行交互演示平台

```bash
python -m serve.platform.app --port 8765
# 浏览器打开 http://127.0.0.1:8765
```

平台只用 Python 标准库启动 HTTP 服务，前端单文件自包含、不加载外部脚本/字体/图片；后端直接调用 `MetricCompiler`、`SemanticSession`、`quality.contracts` 与受控工作流，不是前端另写一套逻辑。页面提供总览、语义查询、质量契约、三路对账、性能实验室（含流式湖仓面板）、受控工作流与证据边界页。

无需服务层即可查看编译计划和 fixture 查询：

```bash
ml explain '{"metrics":["picks","match_count"],"group_by":["player_match__dt"]}'
ml query '{"metrics":["picks"]}' --domain game --engine fixture --show-sql
ml query '{"metrics":["ctr"]}' --domain video --engine fixture --show-sql
python -m metric_platform.build     # 生成指标卡与静态指标站
```

### 复现 MetricFlow 真实差分

额外安装 `.[eval]`（MetricFlow 0.214.0），不需要 GPU 或生产数据：

```bash
python -m pip install -e ".[eval]"
python scripts/build_metricflow_sample.py
python scripts/build_metricflow_queries.py
python scripts/metricflow_adapter.py --self-test
python -m bench.semantic_differential \
  --db data/sample/lake.duckdb \
  --queries bench/metricflow_queries.jsonl \
  --mf-python --out runs/metricflow_diff
```

差分只覆盖双方支持的 simple/ratio/derived 指标；参照 SQL 由 MetricFlow Python Engine 的 `explain()` 生成。样本用于验证语义正确性，不代表生产规模性能或 dbt 全链路验收。

### 运行 TPC-H SF1 基准

```bash
python -m bench.tpch_duckdb --sf 1 --out runs/tpch_duckdb.json
```

由 DuckDB 内置 `tpch` 扩展现场生成 SF1 数据并运行 22 条查询，结果与 `tpch_answers(1.0)` 参考答案逐单元格比对；需要能下载 DuckDB 扩展的网络。

### 真实 LLM Agent 与 BFCL v4 评测

`agent/llm_agent.py` 是一个真实的 OpenAI 兼容工具调用 Agent：模型自行规划调用 `list_metrics` / `describe_metric` / `query_metrics`，读取工具错误并修正参数（如未知指标、维度引用格式），最终回答里的每个数字都由 `agent/verifier.py` 对照查询结果逐单元格校验；校验失败会把问题反馈给模型重试。

```bash
export ML_LLM_BASE_URL="https://<openai-compatible-host>/v1"
export ML_LLM_API_KEY="<api-key>"
export ML_LLM_MODEL="<model-name>"
python -m agent.llm_agent --domain video \
  --question "视频域各 Tab 的 CTR 是多少？请给出 CTR 最高的前三个 Tab 及其 CTR 和曝光次数。" \
  --out runs/llm_agent_demo.json
```

工具调用能力使用公开基准 **BFCL v4**（Berkeley Function Calling Leaderboard）评测：题目与 possible_answer 来自官方 BFCL v4 数据（`bench/data/bfcl/`），判分使用官方 `bfcl-eval` 包的 AST checker（`bfcl_eval.eval_checker.ast_eval.ast_checker`，irrelevance 按官方“不得调用函数”规则）。`bench/bfcl_eval.py` 只负责把官方函数定义转成 OpenAI tools、调用模型、把输出交回官方判分器。

```bash
pip install --no-deps bfcl-eval    # 或设置 BFCL_EVAL_PATH 指向解压后的 bfcl_eval 目录
python -m bench.bfcl_eval --categories simple_python,multiple,parallel,irrelevance \
  --limit 50 --workers 4 --out runs/bfcl_eval.json
```

当前实测（`runs/bfcl_eval.json`，模型 `step-5`，200 题）：**170/200 = 85.0%**；分类：simple_python 42/50（84%）、multiple 43/50（86%）、parallel 41/50（82%）、irrelevance 44/50（88%）。其中 1 题因服务端返回 `Service temporarily unavailable` 计为失败；该结果是固定切片（每类前 50 题）的本地复现，不是官方榜单提交，也不代表 DABstep / Spider 2.0 / BIRD 等数据 Agent 端到端成绩。

### 本地模型 SFT + GRPO（Qwen3-8B，GPU）

`agent/local_model.py` + `bench/bfcl_eval.py --backend local` 让同一套官方题目与官方判分器可以直接评测本地模型和 LoRA 适配器。训练代码在 `training/toolcall/`：

- **数据**（`training/toolcall/data.py`）：公开数据集 Team-ACE/ToolACE（Apache-2.0）解析出 8,975 条工具调用样例，nvidia/When2Call（CC-BY-4.0）过滤掉“请补充参数”的澄清式反问后保留 1,208 条无需调用样例；对 BFCL v4 全部题目做 8-gram 去污染（丢弃 84 + 8 条）；SFT 5,400 条、GRPO 500 条，互不重叠，不含任何 BFCL 题目。
- **SFT**（`training/toolcall/sft.py`）：Qwen3-8B + LoRA r=16/α=32（可训练参数 43.6M，占 0.53%），loss 只在 assistant 回复上计算，320 步、末步 loss 0.0299。
- **GRPO**（`training/toolcall/grpo.py`）：在 SFT 合并权重上新建 LoRA，参考模型关闭适配器；每步 4 提示 × 6 采样，奖励为手写可验证匹配器（`training/toolcall/reward.py`：格式 + 完全匹配 + 仅函数名 + 无需调用判定，无 LLM 判分），组内标准化优势 + PPO clip + KL 0.02，30 步。
- **结果**：基座 184/200（92.0%）→ SFT 185/200（92.5%）→ SFT+GRPO **186/200（93.0%）**；分类见上表。SFT v1 曾因 When2Call 澄清式样例导致 simple_python 从 98% 跌到 64%（模型反问而不调用），过滤澄清样例并降低 no-call 占比后恢复 98%——完整记录在 [docs/training_report.md](docs/training_report.md)。

```bash
python -m training.toolcall.data                       # 需先下载 data/external/toolcall/*（hf-mirror）
python -m training.toolcall.sft --model-path <Qwen3-8B> --data data/toolcall/sft_train.jsonl \
  --out training/runs/toolcall_sft_qwen3_8b_v2 --batch-size 4 --grad-accum 2 --max-len 2048 --max-steps 320
python -m training.toolcall.grpo --model-path <Qwen3-8B> --sft-adapter training/runs/toolcall_sft_qwen3_8b_v2 \
  --prompts data/toolcall/grpo_prompts.jsonl --out training/runs/toolcall_grpo_qwen3_8b \
  --steps 30 --prompts-per-step 4 --group-size 6 --max-new-tokens 160 --lr 5e-5
python -m bench.bfcl_eval --backend local --model-path <Qwen3-8B> \
  --adapter-path training/runs/toolcall_sft_qwen3_8b_v2,training/runs/toolcall_grpo_qwen3_8b \
  --model qwen3-8b-grpo --limit 50 --batch-size 8 --out runs/bfcl_qwen3_8b_grpo.json
```

**NL→MetricQL 执行反馈训练（G-M7）**：`training/nl2mql/dataset.py` 从语义模型生成 5 类问题模板，gold 查询在 `data/sample/lake.duckdb` 上编译执行校验，按指标留出 20% 且 train/eval 用不同措辞模板，8-gram 去污染丢弃 23 条；SFT 574 条（144 步）后 Qwen3-8B 在 207 条 eval 上从 **68/207（32.85%）→ 198/207（95.65%）**（平均执行奖励 0.44 → 1.05），GRPO 12 步（执行反馈奖励）无额外变化（奖励饱和，仅 6/300 条训练提示有失败样本）。这是项目自建模板数据，只作过程证据，不是公开基准。

## 流式湖仓：Kafka → Flink → Paimon

单机部署链路：Kafka 3.9.1（KRaft，单分区主题 `meta_lens_events`）→ Flink 1.20.6 SQL（UTC 1 分钟滚动窗口）→ Paimon 0.9.0 主键表 `meta_lens.dws_video_stream_minute`（按 `dt` 分区，主键 `(dt, window_start, video_id)`）。

```bash
# 1. 启动 Kafka + Flink standalone，并提交流式作业（幂等）
source infra/env.sh
bash stream/start_lakehouse.sh

# 2. 确定性回放 50,001 条事件（40 个视频 × 25 个窗口 + 1 条水位哨兵）
python stream/replay_events.py --events 50000 --videos 40 --minutes 25 \
  --seed 42 --out data/stream/events.jsonl --produce

# 3. 流批对账：以 Kafka 事件为唯一事实来源，在批处理侧重算并与 Paimon 逐行比对
python scripts/verify_lakehouse.py --out runs/lakehouse_ecosystem.json

# 4. 故障恢复 + 迟到侧输出实验：连续 3 次 kill -9 TaskManager，恢复后写入第二批事件与
#    第三批（含 500 条迟到事件，哨兵与迟到事件间隔 5s 让 watermark 先关闭窗口）
python scripts/fault_recovery.py --out runs/fault_recovery.json --faults 3
```

当前实测（`runs/lakehouse_ecosystem.json`）：

- 70,503 条事件（50,001 + 10,001 + 10,501，三批回放），40 个视频、35 个 1 分钟窗口，1,400 个已关闭窗口全部落盘为 1,400 行；
- 批处理侧按 `(window_start, video_id)` 重算的结果与 Paimon parquet 逐行一致，**0 条不一致、0 个待关闭窗口**；曝光 49,498 / 点击 13,558 / 长播 6,944 两侧总量完全相同；
- 迟到侧输出：第三批在哨兵之后写入 500 条事件时间已过期的事件，Flink 侧输出作业（`stream/LateEventSideOutputJob.java`）把它们全部写入 `data/stream/late_events.jsonl`，与批处理侧模拟的迟到事件集合逐条一致（**500/500，0 条不一致**）；主作业按窗口已关闭语义丢弃这些事件，不计入 Paimon 聚合；
- 故障恢复：连续 3 次 `kill -9` TaskManager，每次新 TaskManager 注册后主作业与迟到作业都自动从 checkpoint 恢复（`restored` 各 +1，共 3 次），恢复后再写入第二、三批事件仍正常聚合，最终对账 0 不一致；
- Paimon 结果不依赖 Paimon 查询引擎读取：校验脚本用 DuckDB 直读 parquet，按 `_SEQUENCE_NUMBER` 取同键最新版本并过滤删除/更新前镜像，复现主键表语义；
- 作业配置 `restart-strategy=fixed-delay, attempts=100, delay=2s`，checkpoint 间隔 10s；迟到侧输出作业占第 2 个 slot（`taskmanager.numberOfTaskSlots: 2`）。

工程细节与踩坑记录（Flink `parent-first` classloader、Paimon 主键漏窗口导致覆盖、多分区 watermark 取最小值导致尾窗口不关闭、写入中 parquet 读取重试、`restart-strategy.attempts` 过低等）见 [docs/technical_report.md](docs/technical_report.md) 第 5.6 节。

## 服务器复现命令（批处理链路）

适用于产出实测结果的 Linux 环境：JDK 17、Spark 3.5.10、Iceberg runtime 1.7.1、Python 3.12。先准备数据与本地 Spark 发行版，并检查 `infra/env.sh` 中 `ML_TOOLS`、`ML_TMP` 等绝对路径；其他环境需改为自己的路径。Airflow/StarRocks 未部署。

```bash
source infra/env.sh
bash scripts/setup_env.sh          # 首次安装；需先准备 SPARK_HOME 指向的本地发行版

# 1. 游戏数据：先放好英雄快照，再通过公开 Explorer 接口采集
.venv/bin/python -m ingest.opendota.cli heroes
.venv/bin/python -m ingest.opendota.cli explorer --dataset player_matches --pages 40 --rate 20
.venv/bin/python -m jobs.spark.dwd_dota
.venv/bin/python -m jobs.spark.dws_dota

# 2. 视频数据：将 KuaiRand 文件放到 data/raw/kuairand/27k_events_train_0000.parquet
#    全量用 1.0；小样本用 0.01（种子 42）
.venv/bin/python -m jobs.spark.ods_video --sample-fraction 1.0 --seed 42
.venv/bin/python -m jobs.spark.dwd_video
.venv/bin/python -m jobs.spark.dws_video

# 3. 导出 14 张表，建立 DuckDB 服务层与预聚合表
.venv/bin/python -m jobs.spark.export_serving
.venv/bin/python -m serve.duckdb.build --add-mv

# 4. 对账、指标卡、T3 评测
.venv/bin/python -m semantic.consistency --domain game
.venv/bin/python -m semantic.consistency --domain video
.venv/bin/python -m metric_platform.build
.venv/bin/python -m bench.semantic_differential --queries-per-domain 500
.venv/bin/python -m bench.lineage_perturbation

# 5. Spark Join 性能实验（五策略各 3 轮；先校验输出行数与校验和）
for r in 1 2 3; do for m in default aqe salt broadcast split; do
  .venv/bin/python -m jobs.spark.skew_experiment --mode $m --out experiments/D1/$m-r$r.json
done; done
.venv/bin/python scripts/summarize_skew_experiment.py

# 6. 重建展示站（会重新生成并校验受控工作流报告）
.venv/bin/python -m serve.site.build
```

说明：

- `bench.semantic_differential` 在没有 MetricFlow 参照时只运行 T3 蜕变检查，并在 notes 中明确“不是 T1 差分结果”。`--mf-python` 使用真实 MetricFlow Engine；也支持真实参照清单或命令适配器，见 `bench/metricflow_reference.py`。
- TPC-DS、Nexmark 等命令只提供 runner，不代表已有数据、环境或结果。`bench.tpcds` 要求恰好 99 个查询文件；`bench.nexmark` 要求官方 jar 与完整发行目录。执行前先读 [bench/registry.yaml](bench/registry.yaml)。
- `ops/video_pipeline.sh` 写死了原服务器路径；其他环境应先核对再执行。
- 提供 `Makefile` 与 `bash ops/run_acceptance.sh`，可复现测试、质量注入、对账、指标卡、T3 评测和展示站。
- 重跑 `semantic.consistency --self-test` 会创建篡改视图，应在可写服务层副本上运行。

## 设计要点

- **先聚合后连接、比率后算**：语义模型在编译期检查粒度与 fan-out，过滤/时间条件不可达时拒绝编译，而不是生成一个结果偏大的 SQL。
- **质量契约阻断下游**：行数下限、唯一性、空值率、值域、均值漂移五类契约不仅告警，坏数据必须返回 `BLOCK_DOWNSTREAM`。
- **证据可核对**：每次实验先校验输出行数与校验和，再比较耗时；`runs/code_manifest.json` 记录源码 SHA-256 与树哈希；`scripts/p0_mutation_check.py` 重新注入历史缺陷验证测试能抓住。
- **流批同一口径**：流式窗口固定 UTC，批处理侧用同一窗口定义从 Kafka 事件重算，逐行比对；不拿“看起来差不多”的聚合值当一致。
- **两种分析模式并存**：确定性受控工作流（不调用 LLM，固定问题可回放）与真实 LLM Agent（OpenAI 兼容工具调用，支持规划、工具错误恢复与数字引用校验），两者共用同一套 MetricQL 编译器、查询账本与校验器。

## 当前能力边界

| 状态 | 内容 |
|---|---|
| 已实测 | Spark 批处理 ODS→DWD→DWS、Parquet 导出、DuckDB 服务层、5 项三路径对账、72 张指标卡、35 项蜕变、929 条编译执行、5 个血缘扰动案例、5/5 契约阻断、MetricFlow 固定样本 107/107 一致、Spark 五策略 Join 三轮实验、Kafka → Flink → Paimon 流式对账/迟到侧输出/3 次故障恢复、TPC-H SF1 22/22、BFCL v4 工具调用 170/200（85.0%）、本地 Qwen3-8B SFT+GRPO 186/200（93.0%）、NL→MetricQL 执行奖励 SFT 32.9%→95.7%（项目内）、真实 LLM 工具调用 Agent、交互演示平台 |
| `adapter_ready` | Raha/Baran、TSB-AD、Squeeze/PSqueeze、mpdta/R did、ACIC 2016、BIRD 执行评分 |
| `runnable` | 血缘扰动、OpenDota 对账 runner；OpenDota 当前无 run card，不能声称本次对账通过 |
| `planned` | TPC-DS SF100、Nexmark |
| `requires_api` / `requires_assets` | DABstep、Spider 2.0、BIRD 数据 Agent 开放评测；均未跑 |
| `requires_gpu`（未跑） | BIRD/Spider 上的 NL→SQL SFT+GRPO（本项目只在语义层 NL→MetricQL 与 BFCL 工具调用上完成了 SFT+GRPO） |

没有 root/Docker，因此 StarRocks 由 DuckDB + Parquet 只读服务层替代；StarRocks、Airflow、Marquez、Superset、Tableau Public、Steam、MovieLens 均未部署或未接入。流式生态是单机 7 万事件验证，不是生产吞吐或 Exactly-once 形式化证明；TPC-H 是 SF1 单机内存基准，不是 SF100/集群成绩。BFCL v4 200 题是本地固定切片复现（非官方榜单提交）；GPU 上已完成 Qwen3-8B 的 LoRA SFT+GRPO（BFCL 92.0%→93.0%，提升有限，因基座已强且 GRPO 奖励方差小）；NL→MetricQL 执行奖励 SFT 的 32.9%→95.7% 来自项目自建模板评测，只作过程证据；DABstep / Spider 2.0 / BIRD 等数据 Agent 端到端榜单成绩与 BIRD/Spider 上的 NL→SQL 训练均未产生。

## 目录导航

| 路径 | 用途 |
|---|---|
| [docs/technical_report.md](docs/technical_report.md) | 工程决策、关键实现、实验设计与局限（含流式生态踩坑记录） |
| [docs/acceptance_report.md](docs/acceptance_report.md) | G-M0..G-M9 阶段门状态、证据与缺口 |
| [docs/data_sources.md](docs/data_sources.md) | 数据来源、实测规模与许可边界 |
| [infra/VERSIONS.md](infra/VERSIONS.md) | 实测版本、兼容性依据与未部署组件 |
| [bench/registry.yaml](bench/registry.yaml) | 评测状态与协议的权威登记 |
| [semantic/models](semantic/models) | game / video 语义模型 |
| [semantic/compiler.py](semantic/compiler.py) | MetricQL→SQL 编译器 |
| [jobs/spark](jobs/spark) | Spark 批处理作业 |
| [stream](stream) | Kafka → Flink → Paimon SQL、迟到侧输出作业（Java）、启动脚本与确定性事件回放器 |
| [scripts/verify_lakehouse.py](scripts/verify_lakehouse.py) | 流批对账证据采集 |
| [scripts/fault_recovery.py](scripts/fault_recovery.py) | 多次 TaskManager 故障恢复 + 迟到侧输出实验 |
| [bench/tpch_duckdb.py](bench/tpch_duckdb.py) | TPC-H SF1 公开基准（DuckDB） |
| [bench/bfcl_eval.py](bench/bfcl_eval.py) | BFCL v4 工具调用公开基准（官方 ast_checker 判分，支持本地模型/多适配器批量评测） |
| [agent/local_model.py](agent/local_model.py) | 本地 HuggingFace 模型后端（tools 模板、`<tool_call>`/XML 解析、多 LoRA 顺序合并） |
| [training/toolcall](training/toolcall) | 工具调用 SFT / GRPO / 数据构建 / 可验证奖励 / 困难提示挖掘 |
| [training/nl2mql](training/nl2mql) | NL→MetricQL 数据构建、执行反馈奖励、本地评测 |
| [docs/training_report.md](docs/training_report.md) | GPU 训练实验报告（数据、方法、结果、踩坑与边界） |
| [bench/data/bfcl](bench/data/bfcl) | BFCL v4 官方题目与 possible_answer |
| [agent/llm_agent.py](agent/llm_agent.py) | 真实 LLM 工具调用 Agent（规划 / 工具错误恢复 / 引用校验） |
| [agent/llm_client.py](agent/llm_client.py) | OpenAI 兼容 Chat Completions 客户端（标准库实现） |
| [serve/duckdb/build.py](serve/duckdb/build.py) | DuckDB 服务层 |
| [serve/platform/app.py](serve/platform/app.py) | 标准库交互演示平台 HTTP 服务 |
| [serve/platform/core.py](serve/platform/core.py) | 平台真实库调用（查询/契约/对账/性能/流式/工作流） |
| [serve/platform/page.py](serve/platform/page.py) | 自包含前端页面 |
| [runs/skew_experiment/latest.json](runs/skew_experiment/latest.json) | Spark 五策略 Join 三轮实验汇总 |
| [runs/lakehouse_ecosystem.json](runs/lakehouse_ecosystem.json) | 流式湖仓与流批对账证据 |
| [runs/fault_recovery.json](runs/fault_recovery.json) | TaskManager 故障恢复证据 |
| [runs/tpch_duckdb.json](runs/tpch_duckdb.json) | TPC-H SF1 基准结果 |
| [runs/bfcl_eval.json](runs/bfcl_eval.json) | BFCL v4 200 题评测结果（API 模型 step-5）与逐题明细 |
| [runs/bfcl_qwen3_8b_base.json](runs/bfcl_qwen3_8b_base.json) / [sft_v2](runs/bfcl_qwen3_8b_sft_v2.json) / [grpo](runs/bfcl_qwen3_8b_grpo.json) | 本地 Qwen3-8B 基座 / SFT / SFT+GRPO 的 BFCL v4 结果 |
| [runs/nl2mql_eval_qwen3_8b_base.json](runs/nl2mql_eval_qwen3_8b_base.json) / [sft](runs/nl2mql_eval_qwen3_8b_sft.json) / [grpo](runs/nl2mql_eval_qwen3_8b_grpo.json) | NL→MetricQL 执行奖励评测结果（项目内） |
| [runs/training](runs/training) | 训练元数据、去污染统计与困难提示挖掘摘要 |
| [runs/llm_agent_demo.json](runs/llm_agent_demo.json) | 真实 LLM Agent 工具调用轨迹与校验结果 |
| [lineage](lineage) | 列级血缘抽取与影响分析 |
| [quality](quality) | 数据契约与坏数据演示 |
| [analysis](analysis) | 异常、RCA、比率分解、DID |
| [agent](agent) | 治理工具白名单与报告校验 |
| [tests](tests) / [semantic/tests](semantic/tests) | 自动化测试 |
| [scripts/metricflow_adapter.py](scripts/metricflow_adapter.py) | 真实 MetricFlow Python Engine 参照 SQL 适配器 |
| [runs/code_manifest.json](runs/code_manifest.json) | 源码文件 SHA-256 与树哈希 |

复现时先保留 `runs/**/latest.json`、带时间戳 run card、`reports/*.json`、`data/serving/manifest.json`、测试终端输出和代码版本信息；没有落盘证据的数字不应进入结论。

## 许可

代码以 MIT 许可发布（见 [LICENSE](LICENSE)）。数据来源（OpenDota 公开接口、KuaiRand 曝光日志）的使用边界见 [docs/data_sources.md](docs/data_sources.md)。
