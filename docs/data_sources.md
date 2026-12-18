# 数据来源与使用边界

> 核验日期：2026-12-13。行数来自本项目服务器实测，不用文档数字替代实测。原始数据不分发，复现时按官方来源重新获取。

## 1. Dota 2 / OpenDota

- 官方入口：<https://www.opendota.com/>
- API 文档：<https://docs.opendota.com/>
- 本项目接口：Explorer 数据集 `player_matches`、`matches`，以及 `heroStats` 聚合参考。
- 实测结果：253,681 场对局、2,536,810 条玩家对局明细；采集范围不是 OpenDota 全量历史。
- 字段：`match_id`、`account_id`、`hero_id`、`win`、`kills`、`deaths`、`duration`、`lobby_type`、`start_time` 等，具体以 `ingest/opendota/` 与 `jobs/spark/dwd_dota.py` 的显式 schema 为准。
- 使用边界：遵守 OpenDota 当前 API 条款与限额；核心代码仓库许可不等于 replay 数据许可。未取得明确的数据再分发许可前，不在仓库或公开包中发布原始对局数据。
- 对账限制：`heroStats` 是滚动快照，本地数据没有完全对齐段位、职业比赛、地区、版本和时间窗。`bench/opendota_reconcile.py` 只做诊断比较，不把 <0.5pp 当作数据完整性的充分证明。

## 2. KuaiRand

- 官方仓库：<https://github.com/chongminggao/KuaiRand>
- 官方数据页：<https://zenodo.org/records/10439422>
- 本项目文件：`27k_events_train_0000.parquet` 等视频曝光日志，以及视频、用户维表。
- 实测结果：3,235,996 条视频曝光，日期范围 2022-04-08 至 2022-05-08。这是可用样本，不是 KuaiRand-27K 全量。
- 官方页面列出的规模：KuaiRand-27K 日志约 23 GB、特征约 23 GB；KuaiRand-1K 日志约 829 MB、特征约 3.5 GB。这些是官方说明，不是本项目实测。
- 使用边界：官方页面要求使用时引用论文，但核验时未找到明确许可证文本。研究/展示可引用来源；公开再分发原始数据前需进一步确认 Zenodo 记录与数据提供方条款。

## 3. 未接入的数据源

Steam 评论、MovieLens、TPC-DS 生成数据、Nexmark 输入、Raha/Baran、TSB-AD、Squeeze/PSqueeze、BIRD、Spider 2.0、DABstep 均未作为本地原始数据归档。对应评测状态见 `bench/registry.yaml`；适配器存在不等于数据已下载或基准已运行。

## 4. 体积与复现策略

- 大文件位置：服务器 `/mnt/data_disk_2/lipeishuo/meta-lens/data/`。
- 代码归档只包含脚本、语义模型、测试、报告、run card 和展示快照。
- 视频作业支持固定种子抽样：`--sample-fraction 0.01 --seed 42`；当前没有独立归档的双域 1% 样本数据集，因此不能声称 G-M0 的样本归档门槛已完成。
