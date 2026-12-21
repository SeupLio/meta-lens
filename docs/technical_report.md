# Meta-Lens 技术报告

## 1. 摘要

Meta-Lens 面向“指标口径统一、结果可追溯、变更可分析”的数据产品问题，将批处理数仓、MetricQL 语义层、指标卡、列级血缘、质量契约、分析工作流与公开评测适配器组织在同一工程中。项目的**主线是指标语义层与可核对指标证据链**；批处理湖仓、流式生态、Join 性能实验、真实 LLM Agent 与演示平台均为围绕主线的扩展验证。

当前交付有可核查的实测结果：Dota 2 玩家对局 2,536,810 行 / 253,681 场，KuaiRand 视频曝光 3,235,996 行，视频日期范围 2022-04-08 至 2022-05-08；游戏与视频 5 项指标在三条计算路径上的差值均为 0；72 张指标卡（game 38 / video 34）；35 项语义蜕变检查通过、929 条查询编译执行；5 个执行级血缘扰动案例；5/5 数据契约注入被阻断；真实热点 key 下 5 种 Spark Join 策略三轮实验完成（广播小表较默认中位耗时下降 9.0%）；可运行交互演示平台已交付。

这些结果证明的是**当前 DuckDB + Parquet 服务层上的批处理与语义分析能力**。其中 MetricFlow 已在归档的双域固定样本上完成真实 SQL 差分，结果与边界见 5.2；它不证明完整流批一体湖仓已部署，也不证明 TPC-DS、Nexmark、TSB-AD、Squeeze、R did 或 Agent 公开榜单已经跑通。

本报告中的数字以 [outputs/Meta-Lens-showcase-data.json](../outputs/Meta-Lens-showcase-data.json) 和 [outputs/evidence/](../outputs/evidence/) 中的最终 run card 为可访问证据。原始数据与 `data/serving/serving.duckdb` 仍保留在服务器，不随代码归档；重新运行后，以新生成的 run card 为准。

## 2. 问题定义与范围

### 2.1 工程问题

1. **口径漂移**：同一指标在明细、宽表、看板中分别计算，比率与去重指标尤其容易出错。
2. **指标扇出**：事实表沿一对多维度直接连接，导致聚合行数放大。
3. **证据断裂**：报告数字无法回指到具体 SQL、查询参数和结果单元格。
4. **血缘只看语法**：解析成功不等于解析出的列依赖正确，需要独立真值。
5. **质量规则与评测脱节**：自建注入集只能证明规则会拦截已知坏样本，不能证明公开异常检测能力。
6. **评测夸大**：适配器存在、数据已下载、实验已运行、结果已提交是四种不同状态。

### 2.2 当前范围

- 两个真实业务域：OpenDota Dota 2、KuaiRand 视频曝光。
- 批处理 ODS→DWD→DWS，Parquet 导出，DuckDB 只读服务层。
- 语义模型、MetricQL 编译、执行账本、指标卡、三路径对账。
- 列级血缘、影响分析、执行级扰动方法验证。
- 质量契约、RCA 比率分解、异常检测、交错 DID 基础实现。
- 语义工具白名单和报告数字引用校验。
- T1/T2/T3 评测 runner 与状态登记。

不在当前实测范围：Nexmark 吞吐/p99、StarRocks 服务、Airflow 调度、Marquez 血缘平台、Superset/Tableau 看板、官方榜单提交、BIRD/Spider 上的 NL→SQL 训练。Kafka → Flink → Paimon 流式生态已在服务器单机部署并跑通（见 5.6）；BFCL v4 工具调用已完成本地 200 题复现（见 5.8，非官方榜单提交）；GPU 上的 Qwen3-8B SFT+GRPO 与 NL→MetricQL 执行反馈训练见 5.9。

## 3. 工程决策

### 3.1 用 DuckDB + Parquet 替代 StarRocks 服务层

**约束**：环境无 root、无 Docker，无法按原方案启动 StarRocks。

**实现**：Spark 将 14 张表导出为 Parquet；`serve/duckdb/build.py` 在 `data/serving/serving.duckdb` 中建立 `lake.<schema>.<table>` 视图，直接扫描 Parquet。`--add-mv` 额外建立 `lake.ads.tag_daily_mv` 普通预聚合表。

**收益**：单文件服务层、部署简单、查询延迟可接受、语义层与基础设施解耦。

**代价**：

- DuckDB 不是 StarRocks，不能将结果外推为分布式 OLAP 性能。
- “物化视图”在此是普通表，不是 StarRocks 异步物化视图；刷新需显式重建。
- 没有分布式并发、权限体系和生产高可用验证。
- 外部表联邦查询和 Paimon/Iceberg 双湖表能力均未验证。

### 3.2 语义层先聚合，再连接

核心规则是“每个度量先在自己的语义模型内聚合到请求粒度，模型间再连接”，见 [semantic/compiler.py](../semantic/compiler.py)。维度仅允许沿多对一路径引入；无法安全到达时直接 `CompileError`，而不是生成可能扇出的 SQL。

比率指标保留分子、分母，在外层相除并使用 `NULLIF` 防除零。过滤条件下推至所属模型或可经多对一路径到达的模型。

这一设计把正确性约束放在编译阶段，而不是依赖分析人员记住连接陷阱。

### 3.3 所有服务层查询生成 query_id

`SemanticSession` 将编译 SQL、结果和耗时登记到 SQLite 账本。Agent 工具返回 `query_id`、SQL、结果与行数；报告引用格式为 `[q:<query_id>:<row>:<column>]`。展示站构建时重新执行三次真实语义查询并调用校验器，见 [serve/site/build.py](../serve/site/build.py)。

账本支持审计与重放，但当前归档不包含 Helmsman `replay` 集成，不能声称已满足该阶段门。

### 3.4 自建评测降级为 T3

根据评测方案 v3，50 个手写黄金查询、RCA 植入集、230 题自建问答集只用于开发与回归。公开主结果必须来自 MetricFlow 差分、TPC-DS、Nexmark、Raha/Baran、TSB-AD、Squeeze、R did/ACIC、OpenDota 对账、DABstep/Spider 2.0/BIRD 等外部可对照协议。

因此，35 项蜕变通过不能表述为“与 MetricFlow 一致”；5/5 契约阻断不能表述为“Raha/Baran 单元格 F1”；5 个扰动案例不能表述为“TPC-DS 与 BIRD 全量血缘覆盖率”。

### 3.5 状态登记与证据绑定

[bench/registry.yaml](../bench/registry.yaml) 区分 `planned`、`adapter_ready`、`runnable`、`optional`、`requires_api`、`requires_assets`、`requires_gpu`。`RunCard` 记录环境、数据哈希、指标、产物哈希、开始/结束时间和备注，见 [bench/common.py](../bench/common.py)。

**状态不等于结果**：`runnable` 只表示入口可执行；`adapter_ready` 只表示输入/输出契约就绪。只有存在对应 `latest.json`、数据版本和完整指标，才能声明该次实验完成。

## 4. 关键实现

### 4.1 数据采集与清洗

**游戏域**：

- Explorer 采集玩家对局，游标保存在 SQLite；接口速率可配置。
- JSON 使用显式 schema 解析，避免 `inferSchema` 随脏数据漂移。
- 以 `(match_id, account_id)` 去重，覆盖分页边界重叠。
- 由 `player_slot` 推导阵营，由 `radiant_win` 推导玩家胜负。
- 不足 10 人或胜方不为 5 人的对局写入 `lake.quality.match_quarantine`，不进入 DWD。
- 对局表从合法玩家明细聚合，保证两张表自洽。

**视频域**：

- 读取 KuaiRand parquet，类型收敛到 ODS，不做业务变换。
- `--sample-fraction` 与 `--seed` 支持固定种子抽样。
- DWD 派生字段并处理缺失；DWS 保留 impressions、clicks、long_views 等分子分母。
- `video_daily` 按视频×日、`user_daily` 按用户×日、`tag_daily` 按标签×日聚合。

### 4.2 语义编译器

主要步骤：

1. Pydantic 校验 `MetricQuery`，解析指标、维度、时间粒度、过滤、排序与 limit。
2. 收集指标依赖的度量，按语义模型分组。
3. 解析维度归属；检查多对一路径与共享同义维度。
4. 对汇总模型执行非可加度量保护，特别是 `count_distinct`。
5. 各模型生成聚合子查询，下推可安全下推的过滤。
6. 外层按请求维度 `FULL OUTER JOIN`，计算 ratio/derived/share 等指标。
7. 通过 sqlglot 输出 DuckDB、Spark、StarRocks、Trino、MySQL 方言。

**边界**：方言可生成不代表已在各引擎执行；当前真实执行证据主要是 DuckDB。StarRocks 兼容性只是设计意图。

### 4.3 指标卡与三路径对账

`metric_platform/build.py` 遍历两个领域的所有指标，生成卡片 JSON、SQL 和静态 HTML；`summary.json` 记录卡数与不完整卡。当前快照为 72 张、不完整卡 0。

`semantic/consistency.py` 对 5 项指标执行三路径比较：

| 领域 | 指标 | 明细路径 | 宽表路径 | 第三条路径 |
|---|---|---|---|---|
| game | picks / wins | `dwd.dota_player_match` | `dws.hero_daily` | `dws.region_daily` |
| video | impressions / clicks / long_views | `dwd.video_impression` | `dws.video_daily` | `ads.tag_daily_mv` |

历史实测差值均为 0。该检查验证同一服务层快照内的计数一致性，不是流批一致性，也不是外部权威数据对账。

### 4.4 列级血缘与执行级扰动

`lineage/extract.py` 基于 sqlglot 抽取列依赖；`lineage/impact.py` 在反向图上 BFS，将变更列传播到指标、看板与问答模板。

`bench/lineage_perturbation.py` 的真值不依赖解析器：

1. 从真实表按哈希取确定性样本。
2. 对源列分别施加全量扰动和半量扰动。
3. 重跑查询，比较输出结果。
4. 投影键变化标为控制依赖；键不变、值变化标为数据依赖。
5. 多次扰动取并集，计算预测边的 P/R/F1。

历史结果为 5 个查询、TP=7、FP=8、FN=18，P=0.467、R=0.280、F1=0.350。真值包含 10 条数据依赖和 16 条控制依赖，但当前解析器主要输出数据流边，控制真值单独报告，未作为解析器召回奖励。

**局限**：样本不是 TPC-DS/BIRD；并集真值可能包含扰动副作用；键集合变化只是控制依赖的近似；F1=0.350 是方法验证结果，不是生产级血缘质量结论。

### 4.5 质量契约

`quality/contracts.py` 提供行数下限、唯一性、空值率、值域和均值漂移检查。`quality/demo_injection.py` 构造五类坏数据：行数骤降、主键重复、空值激增、取值越界、分布漂移；历史执行为 5/5 阻断。

该演示证明“这些规则能拦住这些注入”，不等于 Raha/Baran 错误检测 P/R/F1，也不等于 Airflow 下游任务已经自动阻断。当前仓库没有 Airflow DAG。

### 4.6 分析与受控工作流

- RCA：`ratio_decompose.py` 做 mix/rate/interaction 精确分解；`adtributor.py` 做多维贡献归因。
- 异常：STL 残差 + 稳健 z 分数，公开 TSB-AD 适配器支持点指标与 range-aware VUS-PR。
- 因果：事件研究、安慰剂检验、交错 DID 的 group-time ATT 与按组大小加权汇总；支持单位聚类 bootstrap。
- 受控分析工作流：`SemanticTools` 只暴露指标列举、描述、MetricQL 查询、异常、RCA、比率分解等白名单工具，没有任意 SQL 或 shell 工具。当前不调用 LLM、不做自主规划，因此统一称为“受控分析工作流”，不称 Data Agent。
- `answer_metric_question` 是确定性治理流程，逐行引用真实结果单元格，不再把多行合计误标到首行；`causal_check` 接收调用方准备好的面板并运行 DID 估计器，但不自动选择版本事件；`render_chart` 输出可嵌入的 SVG，不是独立图表服务。
- `verify_report` 支持引用定位、百分比、千分位、万/亿和舍入容差，但检查的是数值证据，不是完整自然语言语义。

**已修复的展示闭环问题**：旧版报告把逐日 CTR 查询的首行当成整窗 CTR，且“次数”位于数字与引用之间导致校验器无法识别。现在查询改为整窗聚合，校验器支持中文量词，最终展示报告 `verified=true`、0 个 issue。后续平台联调又发现数值型分组维度值（如 `tab=2`）会被校验器判为未引用，现已为数值维度值补充单元格引用。这证明该条报告闭环通过，但不等于公开 Agent 基准或 10 题端到端验收已完成。

### 4.7 可运行交互演示平台

`serve/platform/app.py` 用 Python 标准库 `ThreadingHTTPServer` 包装真实库调用，不引入 Web 框架，也不重写业务逻辑：

- `/api/query`：真实 `MetricCompiler` + `SemanticSession` 执行 MetricQL，返回 SQL、行、query_id 与账本；非 DuckDB 方言只编译并明确 `executed=false`。
- `/api/contract`：调用 `quality.contracts.run_contract`，覆盖干净数据与五类坏数据。
- `/api/reconcile`：实时比较样本库 DWD 与 `video_daily`，并读取全量历史对账快照。
- `/api/workflow`：调用受控工作流并校验引用，返回 `uses_llm=false`。
- `/api/meta` 与 `/api/evidence`：从样本库、run card 与报告动态汇总数字；页面不硬编码会变的计数。

前端 `serve/platform/page.py` 为单文件自包含 HTML/CSS/JS，无 CDN、无外部字体或脚本。测试覆盖“平台输出等于直接调库”、全部 DOM id 存在、JS 语法检查、页面无硬编码动态数字、错误输入返回 JSON 400、未知路由返回 404。

## 5. 实验设计与结果

### 5.1 数据规模与对账

| 实验 | 设计 | 结果 | 证据 |
|---|---|---|---|
| 游戏全量链路 | Explorer→ODS→去重/隔离→DWD→DWS→导出 | 2,536,810 玩家行，253,681 场 | `outputs/Meta-Lens-showcase-data.json`；历史 `reports/dwd_dota.json` |
| 视频全量链路 | KuaiRand→ODS→DWD→三类 DWS→导出 | 3,235,996 曝光行；日期 2022-04-08 至 2022-05-08 | 同上；历史 `reports/dws_video.json` |
| DWS 行数 | 三种业务粒度分别统计 | video_daily 2,530,321；user_daily 606,780；tag_daily 1,237 | 历史 `reports/dws_video.json` |
| 三路径对账 | 5 项计数指标，相对容差 1e-6 | 差值均 0 | 历史 `reports/consistency_game.json`、`reports/consistency_video.json` |
| 指标卡 | 遍历全部语义指标，检查字段完整性 | game 38、video 34、合计 72、不完整卡 0 | `outputs/Meta-Lens-showcase-data.json` `cards` |

### 5.2 T3 语义蜕变

`bench.semantic_differential` 在固定种子下生成查询，执行可加指标“分组求和=总计”、比率“分子总和/分母总和”等检查。

历史结果：game 16/16、video 19/19，共 35/35；编译执行 929 条；编译 p50 约 2.90ms、执行 p50 约 28.74ms。p50 是当次环境观测，不是跨硬件性能承诺。

**上述 929 条历史运行没有 MetricFlow 参照 SQL，因此不是 T1 差分。** `metricflow_reference.py` 会拒绝空白参照 SQL。

P0 修复另外做了变异敏感性检查：重新注入 6 个旧缺陷后，对应回归测试 6/6 全部失败，无 survivor，所有注入均已还原，见 `runs/p0_mutation.json`。这用于证明测试不是“永远绿”。

新增的 T1 实验使用真实 `metricflow==0.214.0` Python Engine 的 `explain()` 生成参照 SQL，不手写参照。适配器只翻译双方共同支持的 simple/ratio/derived 指标；cumulative/share/retention 不纳入。固定查询集为 107 条（game 55、video 52），数据为固定种子生成、带 SHA-256 的双域样本库，而不是生产全量服务层。结果、数据哈希、查询集哈希与错误明细见 `runs/metricflow_diff/`。该实验证明样本级语义一致性，不代表生产规模性能，也不代表 dbt 项目编译链路已经验收。

### 5.3 T2 血缘方法验证

设计见 4.4。结果以 `runs/lineage_perturbation/latest.json` 为准；当前可访问的历史副本记录 F1=0.350。控制依赖与数据依赖必须分开解读，不能把合并 F1 直接宣传为综合血缘准确率。

### 5.4 T3 质量注入

五类注入各构造一个可执行契约，检查 `ok=false`。历史结果 5/5 阻断。若要声明“下游自动阻断”，还需 Airflow 或等价调度器的任务依赖、告警和恢复证据；当前没有。

### 5.5 Spark Join 倾斜与性能优化实验

在服务器真实 Dota 2 玩家对局明细（2,536,810 行）上，将玩家对局表按 `account_id` 与玩家画像表 Join。热点账号 6,809 行，中位账号 2 行，key 级倾斜约 3,404.5 倍。对比五种策略：默认（关闭 AQE）、AQE 自适应倾斜 Join、加盐（32 盐）、广播小表、热点拆分 + 广播。每策略 3 轮，先要求所有策略输出行数与校验和一致，再比较耗时。

| 策略 | 中位耗时 | 相对默认 | 输出行数 | 校验和 |
|---|---:|---:|---:|---:|
| 默认（无 AQE） | 14.98 s | 1.00× | 2,536,810 | 57324.146 |
| AQE | 14.03 s | 1.07× | 2,536,810 | 57324.146 |
| 广播小表 | 13.63 s | 1.10× | 2,536,810 | 57324.146 |
| 加盐（32 盐） | 15.86 s | 0.94× | 2,536,810 | 57324.146 |
| 热点拆分 + 广播 | 19.01 s | 0.79× | 2,536,810 | 57324.146 |

结论：该数据规模下广播小表最优（中位耗时下降 9.0%），AQE 下降 6.3%，加盐与拆分因数据膨胀或两路作业开销为负收益。实验还发现并修复两个问题：`split` 策略过滤 `~is_hot` 时把 `account_id IS NULL` 的 17 行静默丢掉，修复后输出与基线一致；SparkUI 在 4040 被占用时会换端口，任务指标采集改为读取 `uiWebUrl` 并记录所有含 shuffle 的 stage。

**边界**：单机 Spark 3.5.10、`local[48]`、64 shuffle 分区、256 vCPU / 503 GiB 主机；耗时包含画像构建、热点发现与最终聚合，策略共享固定开销，不是纯 Join 微基准，也不是生产集群性能承诺。证据：`runs/skew_experiment/latest.json` 与 `raw/` 下 15 个原始结果。

### 5.6 流式湖仓生态：Kafka → Flink → Paimon

在服务器单机部署并跑通流式链路：Kafka 3.9.1（KRaft 单节点，单分区主题 `meta_lens_events`）→ Flink 1.20.6 SQL（1 分钟滚动窗口聚合，UTC 时间语义，`stream/flink_kafka_to_paimon.sql`）→ Paimon 0.9.0 主键表 `meta_lens.dws_video_stream_minute`（按 `dt` 分区，主键 `(dt, window_start, video_id)`）。

验证结果（`runs/lakehouse_ecosystem.json` 与 `runs/fault_recovery.json`，由 `scripts/verify_lakehouse.py`、`scripts/fault_recovery.py` 在服务器采集）：

- **流批对账**：`stream/replay_events.py` 以固定种子写入 50,001 条事件（40 个视频 × 25 个 1 分钟窗口 + 1 条水位推进哨兵），3 次故障恢复后再写入第二批 10,001 条（40 个视频 × 5 个窗口 + 1 条哨兵）与第三批 10,501 条（10,000 正常事件 + 1 条哨兵 + 500 条迟到事件），共 70,503 条。以 Kafka 事件为唯一事实来源，在批处理侧按到达顺序模拟 Flink 事件时间窗口重算，与 Paimon 中 1,400 个已关闭窗口逐行比对：**1,400 行全部一致，0 条不一致，0 个待关闭窗口**；曝光/点击/长播总量分别为 49,498 / 13,558 / 6,944，批流两侧完全相同。
- **Paimon 读取口径**：不依赖 Paimon 查询引擎，直接用 DuckDB 读取落盘 parquet；按 `_SEQUENCE_NUMBER` 对同一主键取最新版本，并过滤 `_VALUE_KIND` 为删除/更新前镜像的行，复现主键表语义。
- **迟到侧输出**：第三批在哨兵（`__watermark__`，事件时间 02:05:10）之后写入 500 条事件时间落在 02:00–02:04 的迟到事件。主 Flink SQL 作业按窗口已关闭语义丢弃它们（不计入 Paimon 聚合）；独立迟到侧输出作业（`stream/LateEventSideOutputJob.java`，与主作业消费同一主题、同样的 5 秒 out-of-orderness 与 1 分钟滚动窗口，`sideOutputLateData` → JSONL）捕获到 **500 条，与批处理侧按到达顺序模拟出的迟到事件集合逐条一致（500/500，0 条不一致）**。
- **故障恢复**：连续注入 3 次 TaskManager 故障（`kill -9`）。每次故障后新 TaskManager 注册，主作业与迟到侧输出作业都自动从 checkpoint 恢复（两个作业 `restored` 各 +1，共 3 次；作业配置 `restart-strategy=fixed-delay, attempts=100, delay=2s`）；恢复后再写入第二、三批事件，最终对账仍 0 条不一致、迟到侧输出仍 500/500。第 1、3 次故障采样到 `RUNNING → RESTARTING → RUNNING` 状态迁移，第 2 次因 JobManager 在恢复窗口内未及时响应状态查询，仅记录到恢复后 `RUNNING`（但新 TaskManager ID 与 restored 计数证明发生了恢复）。
- **边界**：单机小样本（7 万事件、1,400 个窗口）验证，不是生产吞吐或 Exactly-once 形式化结论；没有 StarRocks 双湖表性能数据。

**踩坑记录**：

1. **迟到判定的水位时序**：哨兵与 500 条迟到事件连续写入时，Flink 周期性 watermark（默认 200ms 发射一次）还没来得及推进，窗口算子先看到了迟到事件，500 条中有 297 条被主作业当作准时事件计入 Paimon（02:02–02:04 窗口多计、02:00–02:01 正常丢弃）。修法是回放侧在哨兵与迟到事件之间留 5 秒间隔让 watermark 先关闭窗口，并把迟到检测作业的 watermark 发射间隔调小；这本身是流处理里“水位滞后于记录”的真实语义细节。
2. **作业提交幂等检查**：`start_late_detector.sh` 最初用 `grep` 判断作业是否已提交，会把已取消的历史作业也算进去导致误跳过，改为解析 `/jobs/overview` 只认 `state=RUNNING`。
3. Flink 默认 `child-first` classloader，Paimon 读不到 `$FLINK_HOME/lib` 的 Hadoop 客户端类，报 `NoClassDefFoundError: org/apache/hadoop/conf/Configuration`，改为 `parent-first` 后解决。
2. Paimon 建表需要先 `CREATE DATABASE`，且 bucket 表必须定义主键或 `bucket-key`；主键最初只含 `(dt, video_id)`，同一天多个 1 分钟窗口会互相覆盖，改为 `(dt, window_start, video_id)`。
3. Kafka 主题最初为 2 分区，窗口算子取各分区 watermark 的最小值；哨兵只写入其中一个分区时，最后一个窗口一直不关闭（1,000 个预期窗口只落盘 960 个）。改为单分区后 watermark 全局推进，窗口关闭时机可预期。
4. 读取 Paimon parquet 时 Flink 可能正在写新文件，DuckDB 报 `too small to be a Parquet file`；校验脚本跳过过小文件并对解析失败重试。
5. 故障实验最初 `restart-strategy.attempts=10`，TaskManager 被杀后 20 秒内 10 次重启全部失败、作业进入 FAILED；提高到 100 次后可从 checkpoint 恢复。
6. SSH 会话结束会向后台进程发 SIGHUP，Kafka/Flink/平台均需 `setsid nohup` 启动；Windows 同步到 Linux 的脚本带 CRLF，需 `sed -i 's/\r//g'` 清理。

### 5.7 公开评测与基准

| 评测 | registry 状态 | 当前结论 |
|---|---|---|
| TPC-H SF1（DuckDB） | `completed` | lineitem 6,001,215 行；22/22 查询结果与内置参考答案一致；22 查询总耗时 6.41s（中位 222ms，最大 1,008ms，单机 256 核） |
| BFCL v4 工具调用（step-5） | `completed`（本地固定切片） | 200 题 170/200 = 85.0%：simple_python 42/50、multiple 43/50、parallel 41/50、irrelevance 44/50；官方 `bfcl-eval 2026.3.23` AST checker 判分；非官方榜单提交 |
| MetricFlow 真实参照 | `completed`（样本级） | 107/107 一致，0 错误；不是生产规模性能或 dbt 全链路验收 |
| TPC-DS SF100 | `planned` | 未跑；无 99 查询耗时、核时或结果校验 |
| Nexmark | `planned` | 未跑；无吞吐、p99、checkpoint、故障恢复 |
| Raha/Baran | `adapter_ready` | 未跑；无单元格 P/R/F1 |
| TSB-AD | `adapter_ready` | 未跑；无真实数据 VUS-PR |
| Squeeze/PSqueeze | `adapter_ready` | 未跑；无根因集合 F1 |
| mpdta / R did | `adapter_ready` | 未跑；R 参照必须实际运行产生 |
| ACIC 2016 | `adapter_ready` | 未跑；无 ATE 偏差或 CI 覆盖率 |
| OpenDota 对账 | `runnable` | runner 可执行；当前归档无 run card，不能声明本次对账通过 |
| DABstep / Spider 2.0 / BIRD | `requires_api` / `requires_assets` / `adapter_ready` | 未跑；无公开榜单成绩 |
| SFT + GRPO（BFCL 工具调用） | `completed`（本地切片） | Qwen3-8B：基座 184/200（92.0%）→ SFT 185/200（92.5%）→ SFT+GRPO 186/200（93.0%）；官方 ast_checker 判分 |
| NL→MetricQL 执行反馈（项目内） | `completed`（自建数据） | 基座 68/207（32.85%）→ SFT 198/207（95.65%）；GRPO 无额外变化（奖励饱和）；仅过程证据 |
| BIRD/Spider NL→SQL SFT+GRPO | `requires_gpu` | 未跑 |

### 5.8 真实 LLM 工具调用 Agent 与 BFCL v4 公开基准

**Agent 实现**（`agent/llm_client.py`、`agent/llm_agent.py`）：

- 通过 OpenAI 兼容 `/chat/completions` 接口调用模型（配置只从环境变量 `ML_LLM_BASE_URL` / `ML_LLM_API_KEY` / `ML_LLM_MODEL` 读取，不落盘、不进仓库）。
- 工具集复用语义层：`list_metrics`、`describe_metric`（返回 `<model>__<dim>` 维度引用与时间维度）、`query_metrics`（经 `MetricQuery` 校验与 `SemanticSession` 执行，记录 `query_id`、SQL、结果行与耗时）；没有任意 SQL / shell 工具。
- 循环最多 8 步：模型自主规划工具调用 → 工具错误以结构化 JSON 返回（含 `available_metrics` / `available_dimensions` / `hint`）→ 模型修正参数重试；最终回答中的每个数字由 `agent/verifier.py` 对照本次查询结果逐单元格校验，未通过则把 issue 反馈给模型重写。
- 真实运行证据（`runs/llm_agent_demo.json`，模型 `step-5`）：问题“视频域各 Tab 的 CTR 是多少？给出 CTR 最高的前三个 Tab 及其 CTR 和曝光次数”，5 步完成，`verified=true`，0 个 issue；轨迹显示模型先调用 `list_metrics`/`describe_metric`，再调用 `query_metrics`，中途因引用列写错被校验器打回后自行修正。

**BFCL v4 公开基准**（`bench/bfcl_eval.py`）：

- 题目与 `possible_answer` 为官方 BFCL v4 数据（`bench/data/bfcl/`）；判分直接调用官方 `bfcl-eval 2026.3.23` 的 `bfcl_eval.eval_checker.ast_eval.ast_checker`，irrelevance 按官方“不得输出函数调用”规则。脚本只做 OpenAI tools 的 schema 转换、调用模型与结果汇总。
- 固定切片：每类前 50 题，共 200 题，模型 `step-5`，temperature=0，4 并发；结果 **170/200 = 85.0%**：simple_python 42/50（84%）、multiple 43/50（86%）、parallel 41/50（82%）、irrelevance 44/50（88%）。失败原因分布：漏调用/多调用（wrong_count）、参数值或嵌套类型不符、irrelevance 误调用；其中 1 题因服务端返回 `Service temporarily unavailable` 计为失败。
- **边界**：这是本地固定切片复现，不是官方 leaderboard 提交，也不代表 DABstep / Spider 2.0 / BIRD 等端到端数据 Agent 成绩；BFCL 只衡量函数调用选择与参数生成。

### 5.9 GPU 训练实验：Qwen3-8B LoRA SFT + GRPO

服务器有 3 × A100-SXM4-80GB（`nvidia-smi` 因 NVML 用户态库 580.196 与内核模块 580.178.04 版本不一致报错，但 `libcuda` 正常，用匹配的 `libnvidia-ml.so.580.178.04` 修复查询）；环境为 torch 2.14.0+cu130、transformers 5.22.2、peft 0.22.0。完整报告见 [training_report.md](training_report.md)。

**实验 A（权威公开基准 BFCL v4）**：

- 数据：Team-ACE/ToolACE（Apache-2.0）8,975 条工具调用 + nvidia/When2Call（CC-BY-4.0）过滤澄清式反问后 1,208 条无需调用；对 BFCL v4 全部题目做 8-gram 去污染（丢弃 84 + 8 条）；SFT 5,400 条、GRPO 500 条，互不重叠，不含 BFCL 题目。
- SFT：Qwen3-8B + LoRA r=16/α=32（可训练 43.6M，0.53%），loss 只在 assistant 回复，batch 4×2，梯度检查点，max_len 2048，320 步（末步 loss 0.0299）。
- GRPO：在 SFT 合并权重上新建 LoRA，参考模型关闭适配器；每步 4 提示 × 6 采样，手写可验证奖励（格式/完全匹配/函数名/无需调用），组内标准化优势 + PPO clip(0.2) + KL 0.02，30 步。
- 评测：`bench/bfcl_eval.py --backend local` + 官方 `bfcl-eval 2026.3.23` ast_checker，BFCL v4 200 题切片：

| 阶段 | 总通过 | simple_python | multiple | parallel | irrelevance |
|---|---|---|---|---|---|
| 基座 Qwen3-8B | 184/200 (92.0%) | 49/50 | 46/50 | 44/50 | 45/50 |
| SFT v1（1,200 未过滤 no-call） | 168/200 (84.0%) | 32/50 | 41/50 | 46/50 | 49/50 |
| SFT v2（400 过滤后 no-call） | 185/200 (92.5%) | 49/50 | 47/50 | 46/50 | 43/50 |
| SFT v2 + GRPO | **186/200 (93.0%)** | 48/50 | 47/50 | 45/50 | 46/50 |

- 真实踩坑：SFT v1 在 simple_python 上 18 题输出澄清反问（“请补充单位”）而非调用工具，定位为 When2Call 未过滤澄清式样例造成分布偏移；过滤后恢复 98%。GRPO 在 SFT 已强的提示上优势为 0（多数组满奖励），提升有限。
- 边界：本地固定切片复现，非官方榜单提交；GRPO 奖励是手写匹配器而非官方 checker；未评测 simple_javascript、live、multi_turn 类别，未做多随机种子方差。

**实验 B（项目语义层 NL→MetricQL，过程证据）**：

- `training/nl2mql/dataset.py` 生成 5 类模板问题，gold 查询经 `MetricCompiler` + `data/sample/lake.duckdb` 编译执行校验；按指标留出 20% 且 train/eval 不同措辞模板；8-gram 去污染丢弃 23 条；SFT 574、GRPO 300、eval 207。
- SFT（同一 `training.toolcall.sft`，`target=text`）144 步后：**68/207（32.85%）→ 198/207（95.65%）**，平均执行奖励 0.44 → 1.05；基座主要错误为编造 `time` 过滤（compile_error 99）与维度引用错误（dim_wrong 38）。
- 奖励修复：`order_by` 存在并列值（tie）时 SQL 返回顺序不保证，`training/nl2mql/reward.py` 改为“结果集相同且整体按排序键有序”即视为一致，并补充单测。
- GRPO（`--reward metricql`）：对 300 条训练提示各采样 6 次，平均奖励 1.0891，仅 6 条出现失败样本；用这 6 条跑 12 步 GRPO 后评测仍为 198/207（无额外变化）——如实记录为奖励饱和、GRPO 信号不足。
- 边界：自建模板 + 2.6MB 样例库，不是公开基准，只作执行反馈奖励链路的过程证据。

## 6. 复现与可信度

复现步骤见 [README](../README.md)。最低要求是保留：

- 输入数据路径、日期范围、抽样比例与种子。
- 每次运行的 `latest.json` 和时间戳 run card。
- 数据与产物 SHA-256、环境版本、代码 commit。
- 测试终端原始输出，测试数量以最终 pytest 输出为准。
- 失败案例与不一致分类，不只保留成功样本。
- 公开参照的真实来源；不得手抄文献数字充当本次运行结果。

当前归档的代码目录不是 Git 仓库，历史 run card 中 `commit` 为 `unknown`。P0/P1 后新增 `scripts/freeze_code.py`，以源码文件清单与 tree SHA-256 固定版本，结果见 `runs/code_manifest.json`；新实验应将代码 manifest 与 run card 一起归档。这改善了版本绑定，但不等于已有 Git 提交历史。

## 7. 局限与后续工作

### 7.1 数据与口径

- OpenDota 本地数据与公开滚动聚合在职业/非职业、时间窗、段位、地区、模式上不完全可比；对账目标小于 0.5pp 只是诊断，不是数据集等价证明。
- KuaiRand 是平台曝光样本，不代表全部视频消费；随机曝光组样本很小，不能直接宣称无偏实验结论。
- 游戏 patch 维表由观测版本边界构造，不等于 Valve 官方发布日期。
- 当前原始数据未随归档提供，第三方无法仅凭当前目录独立重建全量数字。

### 7.2 系统与工程

- 没有 Airflow 端到端调度、Marquez 任务级血缘、Superset/Tableau 看板。
- 没有 StarRocks 部署，也没有 Exactly-once 端到端形式化证明（流批对账、迟到侧输出与多次故障恢复已完成）。
- Spark 五策略 Join 实验已跑并归档，但只是单机 `local[48]`、254 万行规模的三轮实验，不是分布式集群或 TPC-DS 性能结论；小文件治理前后对比仍缺失。
- 展示页中的 RCA 分解是观察性前后期对比，不是因果效应。
- 受控分析工作流展示报告已通过引用校验；但只有固定问题闭环，仍缺 10 题端到端验收与公开基准，也没有真实 LLM 规划与错误恢复。
- 没有 Helmsman replay、DABstep / Spider 2.0 / BIRD 端到端数据 Agent 榜单、BIRD/Spider NL→SQL 训练数据；BFCL v4 工具调用已完成 200 题本地复现（API 模型 85.0%；本地 Qwen3-8B 基座 92.0% → SFT+GRPO 93.0%，提升有限）。

### 7.3 建议优先级

1. 补齐数据资产、原始 run card 与干净环境复现记录。
2. 将 MetricFlow 样本级差分扩展到生产全量服务层，并归档真实 dbt 项目编译证据。
3. 在有资源环境跑 TPC-DS，先校验结果再报告性能。
4. 获取 TSB-AD、Squeeze、Raha/Baran、mpdta 官方数据并运行 T2。
5. 部署调度与血缘平台，完成 Airflow/Marquez 验收。
6. 流式生态已完成流批对账、迟到侧输出与 3 次故障恢复，下一步只剩 StarRocks 双湖表；真实 LLM Agent、BFCL v4 与 GPU 训练（Qwen3-8B SFT+GRPO、NL→MetricQL 执行奖励）已完成，下一步推进 DABstep / Spider 2.0 / BIRD 端到端榜单与 BIRD/Spider NL→SQL 训练。

## 8. 结论

Meta-Lens 已形成一个可运行、可解释、证据意识较强的湖仓与语义分析工程，真实数据规模、三路径计数一致性、指标卡、T3 蜕变、血缘方法验证、契约注入、Spark 倾斜实验与 Kafka → Flink → Paimon 流式生态都有可核查结果。

当前交付的准确定位是：**真实数据上的 Spark + Iceberg 批处理、Kafka → Flink → Paimon 流式生态与 DuckDB 服务层/语义分析基线已完成实测；StarRocks、生产编排、公开基准和训练链路尚未完成。**
