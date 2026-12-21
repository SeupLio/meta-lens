# Meta-Lens 训练实验报告：LoRA SFT + GRPO（GPU）

本报告记录在 GPU 上补做的两项训练实验。项目主线仍是**指标语义层与可核对指标证据链**；训练属于扩展验证，其中：

- **实验 A（权威公开基准）**：在开源模型 Qwen3-8B 上做工具调用 LoRA SFT + GRPO，用 **BFCL v4 官方题目与官方 `bfcl-eval` AST checker** 判分，报告 base → SFT → GRPO 的通过率变化。训练数据全部来自公开数据集，不含任何 BFCL 题目。
- **实验 B（项目语义层过程证据）**：在 Meta-Lens 语义层上做 NL→MetricQL 的 LoRA SFT + GRPO，奖励使用项目既有的执行反馈奖励（`training/nl2mql/reward.py`，按编译/执行结果和错误类型给分）。评测集为项目自建模板 + 留出指标，**只作为过程证据，不作为权威结论**。

## 1. 环境与硬件

| 项 | 值 |
|---|---|
| GPU | 服务器 3 × NVIDIA A100-SXM4-80GB（共享机器；CUDA 驱动接口可用，`nvidia-smi` 的 NVML 用户态库 580.196 与内核模块 580.178.04 版本不一致，通过 `gameemo/nvml/lib` 下的匹配 `libnvidia-ml.so.580.178.04` 修复查询；训练与评测使用单卡 bf16） |
| 软件 | Python 3.12、torch 2.14.0+cu130、transformers 5.22.2、peft 0.22.0、accelerate 1.16.0、duckdb 2.0.1 |
| 基座模型 | **Qwen3-8B**（`gameemo` 模型目录，bf16），`enable_thinking=False` 非思考模式；评测 greedy（temperature 0） |
| 微调方式 | LoRA r=16、α=32、dropout 0.05，作用于全部线性层（q/k/v/o/gate/up/down）；可训练参数 43,646,976，占总参数 0.53% |
| 本地模型评测后端 | `agent/local_model.py` + `bench/bfcl_eval.py --backend local`：与 API 路径使用同一套官方题目、OpenAI tools 转换与官方判分器 |

## 2. 实验 A：BFCL v4 工具调用（公开基准，官方判分）

### 2.1 训练数据（公开数据集，非 BFCL）

| 数据集 | 许可 | 用途 | 解析结果 | 去污染丢弃 |
|---|---|---|---|---|
| [Team-ACE/ToolACE](https://huggingface.co/datasets/Team-ACE/ToolACE) | Apache-2.0 | 单轮 user → assistant 工具调用（支持多调用/并行调用） | 8,975 条（进入检查 8,891） | 84 条 |
| [nvidia/When2Call](https://huggingface.co/datasets/nvidia/When2Call) | CC-BY-4.0 | “无需调用工具”的拒答/直接回答样例 | 15,000 → 过滤澄清式反问后 1,208（进入检查 1,200） | 8 条 |

- **解析**（`training/toolcall/data.py`）：ToolACE 的 system 文本里嵌有函数 JSON 列表，用 `JSONDecoder.raw_decode` 解析并归一化 JSON Schema（`dict→object`、`str→string` 等），函数名清洗为 `[A-Za-z0-9_-]`；assistant 的 `[Func(a=1, b="x"), ...]` 用括号配对切分 + `ast.parse` 解析关键字参数为结构化调用。
- **When2Call 过滤**：训练语料里约一半是“请补充参数/请问您指的是…”的澄清式反问；这类样例会让模型在参数不全时反问而不是调用工具。只保留不含 `?` 且不含 `could you / please specify / please provide / need more information` 等澄清句式的直接拒答/回答样例。
- **去污染**：对 BFCL v4 全部题目的用户问题计算 8-gram，训练问题与之有任意重叠即丢弃；ToolACE 丢弃 84 条、When2Call 丢弃 8 条。
- **划分**：SFT 5,400 条（5,000 调用 + 400 无需调用）；GRPO 500 条（400 调用 + 100 无需调用），与 SFT 不重叠。

### 2.2 方法

**SFT**（`training/toolcall/sft.py`）：
- 用 Qwen 原生 chat template 渲染 `system(tools) + user + assistant`；工具定义以 OpenAI `tools` 形式传入；loss 只在 assistant 回复（`<tool_call>{"name":...,"arguments":{...}}</tool_call>` 或无需调用文本）上计算，prompt 部分 mask 为 -100。
- LoRA r=16/α=32，lr 1e-4 cosine + 3% warmup，batch 4 × grad_accum 2，max_len 2048，梯度检查点；320 步（约 47% 个 epoch），耗时约 26 分钟，末步 loss 0.0299。

**GRPO**（`training/toolcall/grpo.py`）：
- 策略 = SFT 适配器合并进 Qwen3-8B 后再加新 LoRA；参考模型 = 关闭适配器的 SFT 模型（`disable_adapter()`），无需额外加载副本。
- 每步 4 个提示 × 6 个采样（temperature 0.9，top_p 0.95，max_new_tokens 160）；奖励为可验证匹配器（`training/toolcall/reward.py`，无 LLM 判分）：
  - 正确调用：格式 +0.1、完全匹配（函数名集合 + 参数值归一化相等）+1.0、仅函数名对 +0.3 + 0.4×参数部分分；
  - 无需调用：未输出调用 +1.0，误调用 -0.5；
  - 漏调用 0。
- 组内标准化优势 + PPO clip(ε=0.2) + KL(π‖π_ref) 系数 0.02；30 步，lr 5e-5 cosine，实际 KL 约 0.0004，耗时 703 秒。

**评测**：`bench/bfcl_eval.py --backend local --model-path Qwen3-8B [--adapter-path ...]`，BFCL v4 官方 200 题切片（simple_python / multiple / parallel / irrelevance 各前 50 题），官方 `bfcl-eval 2026.3.23` `ast_checker` 判分，irrelevance 按官方“不得输出函数调用”规则。评测时按顺序合并 SFT 与 GRPO 两个适配器。

### 2.3 结果

| 阶段 | 总通过 | 准确率 | simple_python | multiple | parallel | irrelevance |
|---|---|---|---|---|---|---|
| Qwen3-8B 基座 | 184/200 | 92.0% | 49/50 (98%) | 46/50 (92%) | 44/50 (88%) | 45/50 (90%) |
| SFT v1（1,200 未过滤 no-call） | 168/200 | 84.0% | 32/50 (64%) | 41/50 (82%) | 46/50 (92%) | 49/50 (98%) |
| SFT v2（400 过滤后 no-call） | 185/200 | 92.5% | 49/50 (98%) | 47/50 (94%) | 46/50 (92%) | 43/50 (86%) |
| **SFT v2 + GRPO（30 步）** | **186/200** | **93.0%** | 48/50 (96%) | 47/50 (94%) | 45/50 (90%) | 46/50 (92%) |

证据：`runs/bfcl_qwen3_8b_base.json`、`runs/bfcl_qwen3_8b_sft.json`（v1）、`runs/bfcl_qwen3_8b_sft_v2.json`、`runs/bfcl_qwen3_8b_grpo.json`；训练元数据 `runs/training/toolcall_sft_v1_meta.json`、`toolcall_sft_v2_meta.json`、`toolcall_grpo_meta.json`、`toolcall_decontamination.json`。

**结论**：
- 基座 Qwen3-8B 在本切片已有 92.0%，SFT 把 multiple 提到 94%、parallel 提到 92%，GRPO 再把 irrelevance 从 86% 拉回 92%，最终 **186/200 = 93.0%（+1.0pp，+2 题）**。
- **失败案例与修复**：SFT v1 在 simple_python 上从 98% 跌到 64%，18 道题输出的是“请补充单位/参数”的澄清反问而不是调用。定位为 When2Call 未过滤的澄清式样例造成的分布偏移；过滤澄清样例并把 no-call 占比从 19% 降到 7% 后，simple_python 恢复 98%，整体到 92.5%。
- **GRPO 的边界**：提示来自 ToolACE/When2Call 留出集，SFT 后多数组已满奖励（优势为 0），30 步 × 4 提示只覆盖 120/500 条提示，提升幅度有限；未做困难提示重采样（一次困难提示挖掘在共享 GPU 上过慢被终止）。
- **边界**：本地固定 200 题切片复现，不是官方榜单提交；训练数据不含 BFCL；GRPO 奖励是手写匹配器而非官方 checker；未评测 simple_javascript、live、multi_turn 等类别，未做多随机种子方差。

## 3. 实验 B：NL→MetricQL 执行反馈训练（项目语义层，G-M7）

### 3.1 数据（项目自建，过程证据）

`training/nl2mql/dataset.py` 从 `semantic/models/{video,game}.yml` 的指标/维度元数据生成 5 类问题模板（overall / by_dim / topk / filter / time）：
- gold MetricQuery 经 `MetricCompiler` 编译并在样例库 `data/sample/lake.duckdb` 上执行，编译失败或空结果丢弃（71 条）；
- 按**指标留出**（约 20% 指标只在 eval 出现）且 **train/eval 使用不同措辞模板**；
- 8-gram 去污染：train 897 条中丢弃 23 条与 eval 问题重叠的样本。
- 最终：SFT 574 条、GRPO 300 条、eval 207 条（video 100 / game 107，留出指标 12 个）。

**奖励**：`training/nl2mql/reward.py`（项目既有）——JSON 解析/编译失败 0，执行失败 0.1，结果集不等时按 `metric_wrong / dim_wrong / time_wrong / filter_wrong` 给部分分（0.1–0.5），执行结果完全一致 1.1。并列值（tie）排序判定修复：`order_by` 有并列时允许任意并列顺序，但要求结果集相同且整体按排序键有序（`tests/test_training_reward.py`）。

### 3.2 方法

- **SFT**：复用 `training.toolcall.sft`（`target=text`），system 给出 MetricQuery JSON 字段说明与当前域指标/维度目录，user 为问题，assistant 只输出 JSON。574 条 × 2 epochs → 144 步，lr 1e-4，batch 4×2，max_len 1536，末步 loss 0.0，耗时 844 秒。
- **GRPO**：`training.toolcall.grpo --reward metricql`，奖励调用 `training/nl2mql/reward.py`。对 300 条训练提示用 SFT 模型各采样 6 次（temperature 0.9）：平均奖励 1.0891，仅 **6 条**出现非满奖励（说明策略在训练提示上已接近饱和）。用这 6 条困难提示跑 12 步 GRPO（每步 3 提示 × 6 采样，lr 3e-5，KL 0.02）。

### 3.3 结果

| 阶段 | 完全一致 | 准确率 | 平均奖励 | 错误分布 |
|---|---|---|---|---|
| Qwen3-8B 基座 | 68/207 | 32.85% | 0.4386 | compile_error 99、dim_wrong 38、metric_wrong 1、filter_wrong 1 |
| SFT（144 步） | **198/207** | **95.65%** | 1.0536 | compile_error 8、metric_wrong 1 |
| SFT + GRPO（12 步，6 条困难提示） | 198/207 | 95.65% | 1.0536 | compile_error 8、metric_wrong 1（与 SFT 相同） |

证据：`runs/nl2mql_eval_qwen3_8b_base.json`、`runs/nl2mql_eval_qwen3_8b_sft.json`、`runs/nl2mql_eval_qwen3_8b_grpo.json`；`runs/training/nl2mql_sft_meta.json`、`nl2mql_decontamination.json`、`nl2mql_grpo_hard.summary.json`。

**结论**：基座模型在 MetricQL 任务上主要问题是编造 `time` 过滤、维度引用写错（`video__video_type_name` vs `video_impression__video_type`）和 `op: "="` 而不是 `eq`；SFT 后从 32.85% 提升到 **95.65%（+62.8pp）**，平均奖励 0.44 → 1.05。**GRPO 在该任务上没有带来可测提升（198/207 不变）**：SFT 后策略在 300 条训练提示上 6 次采样平均奖励 1.089，只有 6 条提示出现过失败，可优化空间很小；12 步 GRPO 的 KL 约 0.007，评测结果与 SFT 完全相同。这说明执行反馈奖励在 SFT 已接近饱和时不再是瓶颈，也如实说明 GRPO 只在奖励存在方差的提示上才有梯度信号。
- **边界**：自建模板 + 2.6MB 样例库的评测，不是公开基准，只能作为执行反馈奖励链路的过程证据；结果不能写成“MetricQL 准确率 95.65%”对外宣称。

## 4. 复现与环境

服务器复现（模型与数据集在服务器数据盘，不随仓库分发）：

```bash
# 0) 数据（公开数据集，hf-mirror）
#    data/external/toolcall/{toolace_data.json,when2call_train_sft.jsonl}
python -m training.toolcall.data                 # 生成 data/toolcall/*
python -m training.nl2mql.dataset                # 生成 data/nl2mql/*
# 1) SFT（Qwen3-8B，LoRA）
python -m training.toolcall.sft --model-path <Qwen3-8B> --data data/toolcall/sft_train.jsonl \
  --out training/runs/toolcall_sft_qwen3_8b_v2 --batch-size 4 --grad-accum 2 --max-len 2048 --max-steps 320
python -m training.toolcall.sft --model-path <Qwen3-8B> --data data/nl2mql/train.jsonl \
  --out training/runs/nl2mql_sft_qwen3_8b --batch-size 4 --grad-accum 2 --max-len 1536 --max-steps 150
# 2) GRPO（可验证奖励 / 执行反馈奖励）
python -m training.toolcall.grpo --model-path <Qwen3-8B> --sft-adapter training/runs/toolcall_sft_qwen3_8b_v2 \
  --prompts data/toolcall/grpo_prompts.jsonl --out training/runs/toolcall_grpo_qwen3_8b \
  --steps 30 --prompts-per-step 4 --group-size 6 --max-new-tokens 160 --lr 5e-5
python -m training.toolcall.grpo --model-path <Qwen3-8B> --sft-adapter training/runs/nl2mql_sft_qwen3_8b \
  --reward metricql --prompts data/nl2mql/grpo_hard.jsonl --out training/runs/nl2mql_grpo_qwen3_8b \
  --steps 12 --prompts-per-step 3 --group-size 6
# 3) 评测
python -m bench.bfcl_eval --backend local --model-path <Qwen3-8B> \
  --adapter-path training/runs/toolcall_sft_qwen3_8b_v2,training/runs/toolcall_grpo_qwen3_8b \
  --model qwen3-8b-grpo --limit 50 --batch-size 8 --out runs/bfcl_qwen3_8b_grpo.json
python -m training.nl2mql.eval --model-path <Qwen3-8B> \
  --adapter-path training/runs/nl2mql_sft_qwen3_8b --label qwen3_8b_sft --out runs/nl2mql_eval_qwen3_8b_sft.json
```

**踩坑记录**：
1. 服务器 `nvidia-smi` 报 NVML 版本不匹配，但 CUDA 驱动接口正常（`cuInit=0`，3×A100-80GB）；通过 `LD_LIBRARY_PATH` 指向匹配的私有 `libnvidia-ml.so.580.178.04` 恢复 `nvidia-smi`。
2. SFT batch 8 × 2048 全量 logits 在 8B 模型上 OOM（79GB），改为 batch 4 × grad_accum 2 + 梯度检查点后显存约 35GB。
3. GRPO 参考模型不能直接用 `disable_adapter()` 之外的副本；策略是在 SFT 合并权重上新建 LoRA，参考 = 关闭新适配器的模型，单卡显存足够。
4. GRPO 适配器只保存相对 SFT 合并模型的增量，评测时必须按顺序合并 `sft_adapter,grpo_adapter`（`LocalModel` 支持逗号分隔多适配器）。
5. 多次 `GPU=1` 环境变量没有经 SSH 转发到远端脚本（实际都跑在 GPU0），导致两个 8B 任务共享同一张卡、变慢；后续改为在远端脚本内显式指定 GPU。
6. When2Call 澄清式样例导致 SFT 后模型动辄反问（simple_python 98%→64%），过滤澄清样例并降低 no-call 占比后恢复。
