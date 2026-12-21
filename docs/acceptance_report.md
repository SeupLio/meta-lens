# Meta-Lens 验收报告

## 1. 验收口径

依据：

- `C:/DD/QMDownload/Meta-Lens 分阶段验收手册.md`
- `C:/DD/Browser Download/Meta-Lens 评测方案 v3.md`
- [bench/registry.yaml](../bench/registry.yaml)

状态定义：

- **已完成**：该阶段门的核心交付与硬门槛有可核查证据，且本次归档可独立检查。
- **部分**：已有实现或历史实测，但缺环境、平台、数据、人工核验或完整阶段门证据。
- **未完成**：没有对应实测结果，或仅有设计/适配器，尚未进入可验收状态。

证据说明：最终服务器验收的 run card、报告和测试日志已归档到 [outputs/evidence/](../outputs/evidence/)，展示快照见 [outputs/Meta-Lens-showcase-data.json](../outputs/Meta-Lens-showcase-data.json)。原始数据与 DuckDB 服务层仍保留在服务器，不随代码归档；本报告不把服务器路径当作本地现存文件。

历史最终验收运行 **122 个 pytest 用例，服务器与本地完整套件均全部通过**。P0/P1 与平台建设后新增正确性、差分回归与平台护栏测试，当前完整套件 **144/144 通过**，原始输出见 `runs/pytest-final.txt`。35 项蜕变、929 条编译执行、5 个血缘案例均不是 pytest 用例数。

## 2. 阶段门总览

| 阶段门 | 状态 | 核心已完成内容 | 主要缺口 |
|---|---|---|---|
| G-M0 数据可行性与版本组合 | 部分 | 两个真实数据域已采集并实测规模；数据来源与版本文档、批处理冒烟脚本存在 | 无 1% 抽样归档；四链路湖仓冒烟未通过 |
| G-M1 采集、清洗、埋点 | 部分 | 游标采集、去重、隔离、业务约束对账已实现 | 无 kill 续传/限速实测报告、500 条人工核验、埋点 schema 文档、回放器 |
| G-M2 批处理数仓 | 部分 | 全量批处理、DWS 三路径对账、5/5 契约阻断、五策略 Join 三轮实验 | 无 Airflow、Marquez；小文件治理报告缺失 |
| G-M3 流处理与湖表对比 | 部分 | Kafka → Flink → Paimon：70,503 事件、1,400 个 1 分钟窗口流批对账 0 不一致；500 条迟到事件侧输出 500/500 一致；连续 3 次强杀 TaskManager 全部从 checkpoint 恢复 | 无 StarRocks 双湖表性能数据 |
| G-M4 语义层与指标平台 | 部分 | 50 个手写黄金用例定义、防扇出/去重保护、5 项三路径差值 0、72 张卡、35 项蜕变、929 条编译执行、MetricFlow 样本级 107/107 一致 | 无 StarRocks 实测；无生产全量 MetricFlow 差分；无 Superset/Tableau |
| G-M5 血缘与分析专题 | 部分 | 列级血缘、影响分析、5 个扰动案例、比率恒等式与 DID 实现 | 无全项目 SQL 覆盖率报告、200 次 DID 模拟、20 场景人工核验、版本因果专题 |
| G-M6 Data Agent | 部分 | 白名单、query_id 账本、数字引用校验器、真实服务层报告生成；真实 LLM 工具调用 Agent（规划/错误恢复/引用校验）；BFCL v4 200 题 170/200（85.0%，API 模型）与本地 Qwen3-8B SFT+GRPO 186/200（93.0%），官方 ast_checker 判分 | 无 Helmsman replay、10 题闭环、DABstep/Spider 2.0/BIRD 端到端榜单 |
| G-M7 NL→MetricQL 训练 | 部分 | GPU 环境（3×A100-80GB）记录；Qwen3-8B LoRA SFT 144 步 + GRPO 12 步；去污染 8-gram 报告；项目内 eval 32.85%→95.65%（自建模板，过程证据） | 无 BIRD/Spider 公开 NL→SQL 数据上的 EX 提升；GRPO 因奖励饱和无额外提升 |
| G-M8 数据产品化 | 未完成 | 指标卡与展示站可视为产品化起点 | 无需求看板、30+ 需求、prompt 调优记录、自助问答 PRD |
| G-M9 交付 | 部分 | README、技术报告、验收报告、最终 run card 与测试日志已归档 | 当前归档缺原始数据和服务层，未完成干净环境 L1 + QUICK 复现验收 |

**总结：10 个阶段门中，0 个可判定为完全完成，8 个部分完成，2 个未完成。** 这是按手册硬门槛执行的保守判定，不代表代码没有价值。

## 3. G-M0：数据可行性与版本组合

### 已完成/部分完成

- 真实 OpenDota 游戏数据：2,536,810 玩家对局行、253,681 场。证据：`outputs/Meta-Lens-showcase-data.json` 的 `summary.player_rows`、`summary.matches`；历史路径 `reports/dwd_dota.json`。
- 真实 KuaiRand 视频数据：3,235,996 曝光行，日期 2022-04-08 至 2022-05-08。证据：展示快照 `summary.video_rows`、`summary.video_range`。
- 已有数据规模决策的实质结果：由 KuaiRand 承担百万级曝光规模，游戏域承担真实对局分析；两者均进入 DWD/DWS。
- `infra/env.sh` 记录 JDK 17、Spark 3.5.10、Flink 1.20.6、Kafka 3.9.1、Iceberg 1.7.1、Paimon 0.9.0 的本地路径与版本变量。
- `scripts/smoke_lake.py` 包含 Spark 建 Iceberg 表、追加、MERGE、快照、小文件重写与分区裁剪检查。

### 未完成

- `docs/data_sources.md` 已记录来源、实测规模、字段与许可边界，但 API 获取速率、预计耗时和许可证的最终确认仍需补测。
- `infra/VERSIONS.md` 已记录实测组件、预留组件和官方兼容性链接；它不证明未部署组件已通过兼容性验收。
- `make smoke-lake` 不存在；已有 Makefile 仅覆盖本地可复现验收，脚本只覆盖 Spark→Iceberg，不覆盖 Flink→Paimon、StarRocks 双湖表、Hive Metastore 四链路。
- `outputs/evidence/reports/smoke_lake.json` 已记录 Spark→Iceberg 冒烟 6 项 `ok=true`；这不覆盖 Flink→Paimon、StarRocks 双湖表与 Hive Metastore 四链路。
- `data/sample/` 现有可归档的双域 MetricFlow 正确性样本与哈希清单；它不是业务全量数据的 1% 抽样。视频作业支持 `--sample-fraction 0.01 --seed 42`，但两域统一 1% 抽样仍未验收。
- 无 root/Docker，完整组件组合没有部署。

**判定：部分。** 数据可行性已由真实全量结果证明，版本组合与四链路冒烟未验收。

## 4. G-M1：采集、清洗、埋点

### 已完成/部分完成

- `ingest/opendota/` 实现 Explorer、游标存储、客户端限速与多种采集入口。
- `jobs/spark/dwd_dota.py` 实现显式 JSON schema、`(match_id, account_id)` 去重、阵营/胜负派生、10 人/5 胜校验与 quarantine 隔离。
- `jobs/spark/ods_video.py` 实现 KuaiRand 类型收敛、固定种子抽样与有效键过滤。
- 对账逻辑见 `jobs/spark/common.py`、`jobs/spark/dwd_dota.py`、`jobs/spark/dws_dota.py`、`jobs/spark/dws_video.py`。
- 历史数据规模见展示快照；DWS 统计历史路径为 `reports/dws_video.json`。

### 未完成

- 没有 kill 采集进程后继续运行的验收记录，也没有“无重复、无遗漏”的游标对账报告。
- 没有实际请求速率不超过配置的测试报告。
- 没有每条清洗规则的命中统计与 500 条人工对照核验；不能声明清洗精确率 ≥95%。
- 没有 `tracking_plan.md` 或通过 schema 校验的埋点事件文档。
- 没有乱序/迟到回放器及配置误差报告。
- 没有 24 小时连续采集日志；若以数据转储为主，应明确写出并说明跳过理由，当前文档未完成该说明。

**判定：部分。** 清洗代码存在且全量链路有历史结果，但阶段门要求的操作演示和人工核验缺失。

## 5. G-M2：批处理数仓

### 已完成/部分完成

- 游戏与视频 ODS→DWD→DWS 批处理代码齐全。
- 历史全量结果：游戏 2,536,810 玩家行 / 253,681 场；视频 3,235,996 曝光行；`video_daily` 2,530,321、`user_daily` 606,780、`tag_daily` 1,237 行。证据为展示快照及历史 `reports/dws_video.json`。
- 游戏 picks 2,536,810 / wins 1,268,405；视频 impressions 3,235,996 / clicks 1,223,163 / long_views 841,198；5 项三路径差值均 0。证据为历史 `reports/consistency_game.json`、`reports/consistency_video.json`，定义见 `semantic/consistency.py`。
- `quality/demo_injection.py` 对行数骤降、主键重复、空值激增、取值越界、分布漂移五类坏数据执行契约，历史结果 5/5 阻断。
- 14 张表导出清单见 `jobs/spark/export_serving.py`；历史 manifest 路径为 `data/serving/manifest.json`。
- `jobs/spark/skew_experiment.py` 已在服务器真实 2,536,810 行玩家对局上完成默认/AQE/加盐/广播/热点拆分五策略 × 3 轮实验：广播小表中位 13.63 s（较默认 14.98 s 下降 9.0%），AQE 14.03 s（下降 6.3%），加盐 15.86 s、拆分 19.01 s 为负收益；五策略输出行数与校验和一致。证据：`runs/skew_experiment/latest.json` 与 `raw/` 15 个原始结果。实验中发现并修复 `split` 丢失 17 行 NULL key 与 SparkUI 端口写死两个问题。

### 未完成

- 没有 Airflow DAG 或端到端调度成功记录。
- 没有 Marquez 任务级血缘。
- 五策略对比是单机 `local[48]`、254 万行规模三轮实验，不是分布式集群或 TPC-DS 性能结论；没有基尼系数等更完整的热点分布指标。
- 没有小文件治理前后文件数与查询耗时报告。
- 契约演示没有与调度器下游任务阻断、告警和恢复联动；不得写成 Airflow 已阻断。

**判定：部分。** 批处理、对账与倾斜对比有实测，平台编排和小文件治理报告仍缺失。

## 6. G-M3：流处理与湖处理对比

### 已部署并跑通（单机）

- **Kafka → Flink → Paimon 流式管道已在服务器部署并跑通**：Kafka 3.9.1 KRaft 单节点、单分区主题 `meta_lens_events`；Flink 1.20.6 standalone 集群；Paimon 0.9.0 主键表 `meta_lens.dws_video_stream_minute`（按 `dt` 分区，主键 `(dt, window_start, video_id)`，UTC 1 分钟滚动窗口）。
- **流批对账**：`stream/replay_events.py` 确定性回放三批事件（50,001 + 10,001 + 10,501 = 70,503 条，40 个视频 × 35 个窗口 + 3 条水位哨兵 + 500 条迟到事件）。批处理侧从 Kafka 原始事件按到达顺序重算，与 Paimon 落盘结果逐行比对：**1,400 个已关闭窗口 / 1,400 行全部一致，0 条不一致，0 个待关闭窗口**；曝光 49,498 / 点击 13,558 / 长播 6,944，批流总量完全相同。证据：`runs/lakehouse_ecosystem.json`（`scripts/verify_lakehouse.py` 采集）。
- **迟到侧输出**：第三批在哨兵之后写入 500 条事件时间已过期的事件；主作业丢弃、独立 Flink 侧输出作业（`stream/LateEventSideOutputJob.java`）捕获并写入 JSONL，与批处理侧模拟结果逐条一致（**500/500，0 条不一致**）。
- **多次故障恢复**：连续 3 次 `kill -9` TaskManager，每次新实例注册，主作业与迟到作业均从 checkpoint 恢复（`restored` 各 +1，共 3 次），恢复后继续处理第二、三批事件，最终对账 0 不一致、迟到侧输出 500/500。证据：`runs/fault_recovery.json`（`scripts/fault_recovery.py` 采集）。
- 一键启动脚本：`source infra/env.sh && bash stream/start_lakehouse.sh`；SQL：`stream/flink_kafka_to_paimon.sql`；回放：`stream/replay_events.py`。

### 已有但不算完成

- `bench/nexmark.py` 是官方 Nexmark Flink 发行版的调用与结果校验 runner，会检查 jar、配置和查询资产；Nexmark 仍为 `planned`，未跑吞吐/p99/故障恢复。
- `infra/env.sh` 中有 Flink/Kafka/Paimon 路径变量。

### 未完成

- 没有 StarRocks 同时查询 Iceberg/Paimon 外部表证据。
- 没有 Iceberg vs Paimon 吞吐、upsert、点查、聚合、文件数与 compaction 报告。
- 没有物化视图前后 p50/p95。
- 流式链路是单机小样本验证，不是生产吞吐或 Exactly-once 结论。

**判定：部分完成。** 流批对账、迟到侧输出与 3 次故障恢复均已完成；StarRocks 双湖表与性能对比仍缺失。

## 7. G-M4：语义层与指标平台

### 已完成/部分完成

- `semantic/tests/golden/cases.py` 定义 50 个黄金用例，期望结果来自独立手写 SQL，不调用编译器生成期望，避免自证循环。是否全部通过以最终 pytest 输出为准。
- `semantic/compiler.py` 实现先聚合后连接、多对一维度校验、比率后算、过滤下推、方言输出与 count_distinct 保护。
- `semantic/tests/` 覆盖编译器、扇出、去重与黄金用例；测试总数不预填。
- 历史 5 项三路径对账差值均为 0，见第 5 节证据。
- 历史 72 张指标卡：game 38、video 34，不完整卡 0。证据：展示快照 `cards`；生成器 `metric_platform/build.py`。
- T3 蜕变 35/35（game 16、video 19），编译执行 929 条。证据：展示快照 `semantic.metrics`。
- 当前展示站可从真实服务层数据与 run card 构建，见 `serve/site/build.py`。

### 未完成

- 黄金用例只在 DuckDB fixture 上设计；没有 StarRocks 两种方言的全量通过报告。
- MetricFlow 0.214.0 真实 Python Engine 已生成参照 SQL：固定 107 条查询（game 55 / video 52）全部执行并比较，107/107 一致、0 错误。证据：`runs/metricflow_diff/latest.json` 与 `mismatches.json`。这是归档双域样本上的正确性实验，不是生产全量服务层性能结果；cumulative/share/retention 不在双方语义交集内。
- 没有 Superset 游戏/视频看板截图，没有 Tableau Public 链接。当前静态指标站不能替代该报告项。
- 跨两个语义模型的人工查询验收没有完整记录。

**判定：部分。** 编译器与指标平台核心能力已有，外部差分、StarRocks 与看板报告项缺失。

## 8. G-M5：血缘与分析专题

### 已完成/部分完成

- `lineage/extract.py` 实现 SQL 列级血缘抽取；`lineage/impact.py` 实现变更列到下游指标、看板、问答模板的 BFS 影响分析。
- `bench/lineage_perturbation.py` 实现执行级扰动真值，数据依赖与控制依赖分开统计。
- 历史 5 个查询案例：TP=7、FP=8、FN=18，P=0.467、R=0.280、F1=0.350；以 `runs/lineage_perturbation/latest.json` 为准，当前可访问副本为展示快照 `lineage`。
- `analysis/rca/ratio_decompose.py` 实现 mix + rate + interaction 恒等式；展示站使用真实 KuaiRand 前后期做分解。
- `analysis/causal/did.py` 实现事件研究、安慰剂与交错 ATT；`bench/causal_reproduce.py` 提供 mpdta/R did 与 ACIC 对照 runner。

### 未完成

- 没有全项目 SQL 解析覆盖率 ≥95% 的统计与失败清单。
- 没有 TPC-DS/BIRD 全量血缘真值；当前真值来自真实表确定性样本上的 5 个自定查询。
- 没有 sqllineage、OpenLineage 在同集上的完整对照结果；适配器可用不等于对比已跑。
- 没有已知效应模拟面板重复 200 次、CI 覆盖率 90%–98% 和平行趋势破坏检验记录。
- 没有 20 个影响分析场景的人工核验报告。
- 没有 ≥6 次版本改动的事件研究、安慰剂、TWFE 与交错稳健估计对比专题。
- 没有 300 条方面级情感标注 F1；玩家分群/流失与视频用户理解报告未形成。

**判定：部分。** 方法与基础实现存在，但公开真值规模、模拟验证和业务专题不足。

## 9. G-M6：Data Agent（确定性工作流 + 真实 LLM 工具调用 Agent）

### 已完成/部分完成

- `agent/tools.py` 定义白名单，没有任意 SQL 或 shell 工具；`assert_safe_toolset` 做静态检查。
- `semantic/executor.py` 与 `agent/tools.py` 保留 query_id、SQL、结果与耗时。
- `agent/verifier.py` 能检查无引用数字、未知查询、单元格不匹配，并支持百分比、千分位、万/亿与舍入。
- `serve/site/build.py` 通过真实 MetricQL 查询生成展示报告并执行校验。
- **真实 LLM 工具调用 Agent**：`agent/llm_client.py` + `agent/llm_agent.py` 通过 OpenAI 兼容接口调用模型，工具为 `list_metrics` / `describe_metric` / `query_metrics`；工具错误返回结构化提示，模型可修正重试；最终回答经 `verify_report` 校验，失败会反馈给模型重写。证据 `runs/llm_agent_demo.json`（5 步、`verified=true`）。
- **BFCL v4 公开基准**：`bench/bfcl_eval.py` 使用官方题目与 possible_answer，调用官方 `bfcl-eval 2026.3.23` 的 AST checker 判分；200 题（每类前 50）170/200 = 85.0%（simple_python 84%、multiple 86%、parallel 82%、irrelevance 88%）。证据 `runs/bfcl_eval.json`。这是本地固定切片复现，不是官方榜单提交。
- RCA 与异常工具已有实现入口。

### 未完成

- **展示报告校验已修复并通过**：`outputs/Meta-Lens-showcase-data.json` 中 `agent.verified=true`，0 个 issue；这只证明该条真实服务层报告闭环通过，不等于公开基准或 10 题端到端验收完成。
- 没有 Helmsman G-H1b 通过证据，也没有 Helmsman replay 回放。
- 没有 10 个端到端问题闭环报告。
- 没有 D9 RCA Recall@1/3/5、误报率及多基线对照。
- 没有游戏 150 题、视频 80 题执行准确率与有/无校验器对照。
- 没有跨域迁移“新增配置行数、Agent 代码 git diff=0”的自动门证据。
- DABstep、Spider 2.0、BIRD 等端到端数据 Agent 榜单未跑；BFCL v4 仅衡量函数调用选择与参数生成，不能替代端到端分析能力验收。
- `causal_check` 仅接受调用方准备好的面板并运行三种 DID 估计器，不能自动完成版本事件选择；`render_chart` 输出可嵌入的 SVG，但没有独立图表服务。

**判定：部分。** 已补上真实 LLM 工具调用 Agent 与 BFCL v4 公开基准（85.0%），治理与校验组件存在；但阶段门仍缺 Helmsman 回放、10 题闭环与 DABstep/Spider 2.0/BIRD 端到端成绩。

## 10. G-M7：NL→MetricQL 训练

### 已完成/部分完成

- GPU 环境记录：服务器 3×A100-SXM4-80GB（CUDA 可用；NVML 版本不匹配用私有 `libnvidia-ml.so.580.178.04` 修复），torch 2.14.0+cu130、transformers 5.22.2、peft 0.22.0；模型 Qwen3-8B。
- `training/nl2mql/reward.py`：执行反馈奖励，区分编译/执行/指标/维度/时间/过滤错误；修复并列值排序判定并补单测（`tests/test_training_reward.py`）。
- 数据：`training/nl2mql/dataset.py` 生成 5 类模板问题，gold 查询经 `MetricCompiler` + DuckDB 样例库校验；按指标留出 20% 且 train/eval 不同措辞模板；8-gram 去污染丢弃 23 条；SFT 574 / GRPO 300 / eval 207。
- SFT：`training/toolcall/sft.py`（target=text），144 步，末步 loss 0.0；eval **68/207（32.85%）→ 198/207（95.65%）**，平均执行奖励 0.44 → 1.05（`runs/nl2mql_eval_qwen3_8b_{base,sft}.json`）。
- GRPO：`training/toolcall/grpo.py --reward metricql`，12 步（困难提示 6/300，奖励饱和）；eval 仍 198/207，无额外提升（`runs/nl2mql_eval_qwen3_8b_grpo.json`）。
- 公开基准侧同步完成 BFCL v4 工具调用 Qwen3-8B SFT+GRPO：基座 92.0% → SFT 92.5% → GRPO 93.0%（官方 ast_checker 判分，`runs/bfcl_qwen3_8b_*.json`）。

### 未完成

- BIRD train + Spider train 上的 NL→SQL SFT/GRPO、BIRD dev EX 提升与成本/延迟对比（registry `nl2sql_grpo` 仍为 `requires_gpu`）。
- NL→MetricQL 的 95.65% 来自项目自建模板评测，不是公开基准；GRPO 未带来可测提升（奖励饱和）。

**判定：部分完成。** 奖励函数、数据构建、去污染、SFT/GRPO 训练与评测链路已在 GPU 上跑通，但公开 NL→SQL 榜单成绩仍未产生。

## 11. G-M8：数据产品化

### 已有但不算完成

- 指标卡与静态展示站提供了初步产品形态。
- 白名单 Agent 提供了治理查询入口。

### 未完成

- 没有需求看板及每周更新记录。
- 没有 30+ 需求、模板抽象与自助比例统计。
- 没有两份各 ≥5 轮、包含失败轮次的 prompt 调优记录。
- 没有自助问答 PRD 与可验收原型。
- 没有需求澄清记录与状态流转证据。

**判定：未完成。** 当前成果不能替代产品运营与需求管理证据。

## 12. G-M9：交付

### 已完成/部分完成

本次新建：

- [README.md](../README.md)：ASCII 架构图、真实数字与证据路径、快速开始、服务器复现命令、目录导航。
- [docs/technical_report.md](technical_report.md)：工程决策、关键实现、实验设计与局限。
- [docs/acceptance_report.md](acceptance_report.md)：本报告。
- 可运行交互演示平台：`python -m serve.platform.app --port 8765`，真实调用查询编译器、质量契约、对账、性能实验与受控工作流；前端自包含，无外部依赖。

文档明确区分已实测、历史快照、`planned`、`adapter_ready` 与未部署组件，没有修改代码或 registry。

### 未完成

- 当前归档已包含最终 `runs/`、`reports/` 证据，但仍缺原始数据与 `data/serving/serving.duckdb`，无法仅凭归档执行全量 L1。
- 没有干净环境中从抽样数据跑通 L1 全流程并复现一个 QUICK 实验的记录。
- 历史 run card 的 commit 为 `unknown`；P0/P1 后已用 `runs/code_manifest.json` 的源码树 SHA-256 固定快照，但仍缺 Git 提交历史。
- 没有第三方按 README 独立复现的签收记录。

**判定：部分。** 文档交付已补齐，干净环境复现验收尚未完成。

## 13. 公开评测状态核对

| 评测 | 登记状态 | 验收结论 |
|---|---|---|
| MetricFlow 真实参照 | `completed`（样本级） | 真实 Python Engine 生成 SQL，107/107 一致、0 错误；生产全量差分尚未跑 |
| TPC-H SF1（DuckDB） | `completed` | 22/22 查询与参考答案一致；lineitem 6,001,215 行；总耗时 6.41s |
| BFCL v4 工具调用 | `completed`（本地切片） | 200 题 170/200 = 85.0%；官方 `bfcl-eval 2026.3.23` AST checker 判分；非官方榜单提交 |
| TPC-DS | `planned` | 未跑，无 SF100/99 查询/核时数据 |
| Nexmark | `planned` | 未跑，无流处理指标 |
| Raha/Baran | `adapter_ready` | 未跑，5/5 契约阻断不是单元格 F1 |
| TSB-AD | `adapter_ready` | 未跑，无真实数据 VUS-PR |
| Squeeze/PSqueeze | `adapter_ready` | 未跑，无根因集合 F1 |
| mpdta / R did | `adapter_ready` | 未跑，无 R 实际运行参照 |
| ACIC 2016 | `adapter_ready` | 未跑，无 ATE 偏差/覆盖率 |
| OpenDota 对账 | `runnable` | runner 存在；当前归档无 run card，不能判定对账通过 |
| DABstep | `requires_api` | 未跑，无 hard 集提交 |
| Spider 2.0-lite/DBT | `requires_assets` | 未跑，无本地/云端子集结果 |
| BIRD | `adapter_ready` | 执行评分适配器存在；开放 Agent 评测未跑 |
| SFT + GRPO | `requires_gpu` | 未跑，无训练提升 |

## 14. 明确未实现/未验证清单

- Airflow DAG 与调度 UI：未实现、未部署。
- Marquez 任务级血缘：未实现、未部署。
- Superset 游戏/视频看板：未实现；Tableau Public：无作品。
- Steam 数据：未使用；MovieLens：未使用。
- Kafka → Flink → Paimon 流式生态：已部署并跑通（单机：70,503 事件、1,400 个窗口流批对账 0 不一致、迟到侧输出 500/500、3 次 TaskManager 强杀恢复）；StarRocks 未部署。
- Exactly-once 端到端语义未做形式化验证。
- TPC-H SF1：22/22 答案一致；MetricFlow 生产全量差分：未跑，归档样本级真实参照已完成。
- TPC-DS、Nexmark、TSB-AD、Squeeze、R did 真实参照：未跑。
- BFCL v4 工具调用：200 题本地复现 170/200（85.0%，API 模型 step-5）；本地 Qwen3-8B 基座 184/200（92.0%）→ SFT 185/200（92.5%）→ SFT+GRPO 186/200（93.0%），官方 ast_checker 判分；DABstep/Spider 2.0/BIRD 端到端公开成绩：未产生。
- GPU 训练：已完成 Qwen3-8B LoRA SFT+GRPO（BFCL 工具调用、NL→MetricQL 执行奖励）；BIRD/Spider NL→SQL 训练未跑。
- 受控工作流展示报告当前校验：通过；真实 LLM Agent 演示 `verified=true`（单条闭环，不等于 10 题端到端验收）。
- 干净环境全量/抽样复现签收：未完成。

## 15. 下一步验收建议

1. **先补证据**：归档原始数据说明、run card、测试输出、数据哈希与代码版本。
2. **修 Agent 闭环**：让展示报告通过 `verify_report`，保留失败与修复记录。
3. **补 G-M0/G-M1**：数据源表、版本兼容说明、两域 1% 抽样、续传/限速/人工核验。
4. **补 G-M2/G-M3**：部署 Airflow/Marquez，完成小文件治理报告；流式生态已完成流批对账、迟到侧输出与多次故障恢复，下一步只剩 StarRocks 双湖表。
5. **补 G-M4/G-M5**：MetricFlow 真实差分、StarRocks 执行、公开血缘真值、DID 200 次模拟与人工核验。
6. **推进 T1 Agent 与公开 NL→SQL 训练**：BFCL v4 工具调用已完成 API（85.0%）与本地 Qwen3-8B SFT+GRPO（93.0%）复现，NL→MetricQL 执行奖励链路已跑通（项目内 32.9%→95.7%）；下一步按官方协议跑 DABstep / Spider 2.0 / BIRD 端到端榜单，并补 BIRD/Spider train 上的 NL→SQL SFT+GRPO。
